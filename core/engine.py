"""Orchestrates: select tables -> build prompt -> generate -> guard -> execute -> self-correct."""
from __future__ import annotations

import re
import threading
import time
from dataclasses import asdict, dataclass, field

import pandas as pd

from core import sql_guard
from core.config import Settings, get_settings
from core.llm import GeminiClient
from core.prompt import SYSTEM, build_prompt, build_repair_prompt, load_few_shot, pick_examples
from core.schema import SchemaCatalog, Selection


@dataclass(frozen=True)
class PipelineOptions:
    """Each flag is one accuracy technique, so the eval can measure them one at a time."""
    descriptions: bool = True        # data dictionary in the prompt
    values: bool = True              # value grounding (allowed values, date ranges)
    few_shot: int = 4                # matched few-shot examples (0 = none)
    self_correct: bool = True        # retry on errors / empty results
    table_selection: bool = False    # send only relevant tables instead of the full schema
    max_tables: int = 4


PRESETS: dict[str, PipelineOptions] = {
    "baseline": PipelineOptions(descriptions=False, values=False, few_shot=0, self_correct=False),
    "+dictionary": PipelineOptions(few_shot=0, self_correct=False),
    "+few_shot": PipelineOptions(self_correct=False),
    "+self_correction": PipelineOptions(),
    "+table_selection": PipelineOptions(table_selection=True),
}


@dataclass
class Attempt:
    sql: str
    error: str | None
    rows: int | None
    latency_s: float
    input_tokens: int
    output_tokens: int
    reason: str            # why this attempt happened: initial | error | empty_result
    simulated_fault: bool = False


@dataclass
class RunResult:
    question: str
    sql: str | None
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    error: str | None = None
    attempts: list[Attempt] = field(default_factory=list)
    selection: Selection | None = None
    latency_s: float = 0.0

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def df(self) -> pd.DataFrame:
        return pd.DataFrame(self.rows, columns=self.columns)

    @property
    def tokens(self) -> tuple[int, int]:
        return sum(a.input_tokens for a in self.attempts), sum(a.output_tokens for a in self.attempts)

    def trace(self) -> dict:
        return {"attempts": [asdict(a) for a in self.attempts], "latency_s": round(self.latency_s, 2),
                "tables": self.selection.tables if self.selection else None}


class Engine:
    def __init__(self, settings: Settings | None = None, llm: GeminiClient | None = None):
        self.settings = settings or get_settings()
        self.llm = llm or GeminiClient(self.settings)
        self.conn = sql_guard.connect_readonly(self.settings.db_path)
        self._db_lock = threading.Lock()   # one SQLite connection, shared across eval worker threads
        meta_conn = sql_guard.connect_readonly(self.settings.db_path, authorize=False)
        self.catalog = SchemaCatalog(self.settings, meta_conn, self.llm)
        meta_conn.close()
        self.few_shot_pool = load_few_shot(self.settings.few_shot_path)

    def run(self, question: str, options: PipelineOptions = PipelineOptions(), *,
            simulate_fault: bool = False, model: str | None = None) -> RunResult:
        start = time.perf_counter()
        result = RunResult(question=question, sql=None)

        tables = None
        if options.table_selection:
            result.selection = self.catalog.select_tables(question, options.max_tables)
            tables = result.selection.tables
        examples = pick_examples(question, self.few_shot_pool, options.few_shot) if options.few_shot else []
        prompt = build_prompt(question, self.catalog, tables, descriptions=options.descriptions,
                              values=options.values, examples=examples)

        max_attempts = 1 + (self.settings.max_retries if options.self_correct else 0)
        current_prompt, reason, reviewed_empty = prompt, "initial", False
        for i in range(max_attempts):
            llm_out = self.llm.generate(SYSTEM, current_prompt, model=model)
            sql = sql_guard.extract_sql(llm_out.text)
            fault = simulate_fault and i == 0
            if fault:
                sql = self._inject_fault(sql)
            attempt = Attempt(sql, None, None, llm_out.latency_s, llm_out.input_tokens, llm_out.output_tokens, reason, fault)
            result.attempts.append(attempt)
            result.sql = sql

            if reason == "empty_result" and _norm(sql) == _norm(result.attempts[-2].sql):
                # Model reviewed the empty result and stands by its query: accept it.
                result.error, result.columns, result.rows = None, prev_cols, []
                attempt.rows = 0
                break

            try:
                cols, rows = self.execute(sql)
            except Exception as e:  # noqa: BLE001 - every failure is fed back to the model
                attempt.error = f"{type(e).__name__}: {e}"
                result.error = attempt.error
                current_prompt, reason = build_repair_prompt(prompt, sql, attempt.error), "error"
                continue

            attempt.rows = len(rows)
            result.error, result.columns, result.rows = None, cols, rows
            if rows or reviewed_empty or not options.self_correct:
                break
            # Zero rows: ask the model once to double-check filters; it may keep the query.
            reviewed_empty, prev_cols = True, cols
            current_prompt = build_repair_prompt(
                prompt, sql, "The query ran but returned no rows. Check filter values, spelling, joins and "
                             "date ranges against the schema. If no rows is the correct answer, return the query unchanged.")
            reason = "empty_result"

        if result.error and reviewed_empty:
            # A "fix" for an empty result failed; fall back to the earlier valid (empty) answer.
            valid = next(a for a in result.attempts if a.error is None and a.rows == 0)
            result.sql, result.error, result.columns, result.rows = valid.sql, None, prev_cols, []

        result.latency_s = time.perf_counter() - start
        return result

    def execute(self, sql: str) -> tuple[list[str], list[tuple]]:
        """Validate and run SQL through the safety layer (also used for gold SQL in the eval)."""
        guarded = sql_guard.validate(sql, self.settings.max_rows)
        with self._db_lock:
            return sql_guard.execute(self.conn, guarded.sql, self.settings.query_timeout_s)

    def _inject_fault(self, sql: str) -> str:
        """Demo only: rename one real column to a plausible-but-wrong name to show self-correction."""
        for t in self.catalog.tables.values():
            for c in t.columns:
                if c.type == "REAL" and re.search(rf"\b{c.name}\b", sql):
                    return re.sub(rf"\b{c.name}\b", f"{c.name}_usd", sql)
        for t in self.catalog.tables.values():
            for c in t.columns:
                if len(c.name) > 4 and not c.name.endswith("_id") and re.search(rf"\b{c.name}\b", sql):
                    return re.sub(rf"\b{c.name}\b", f"{c.name}_v2", sql)
        return sql + " WHERE"


def _norm(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip().rstrip(";").lower()
