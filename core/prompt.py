"""Prompt assembly: schema context + matched few-shot examples + rules + question."""
from __future__ import annotations

from dataclasses import dataclass

import yaml

from core.schema import SchemaCatalog, _tokens

SYSTEM = (
    "You are a careful analytics engineer. You translate business questions into a single "
    "read-only SQLite query. Return only the SQL, with no explanation."
)

RULES = """Rules:
- Write ONE SQLite SELECT statement (CTEs allowed). Never modify data.
- Use only the tables and columns listed above, with their exact names.
- Use explicit JOIN ... ON clauses.
- Text values must match the listed values exactly (case-sensitive).
- Dates are ISO text. For date ranges prefer >= start AND < end.
- Relative periods (today, last N days, this year, last month, last quarter) are relative to date('now'),
  not to the data snapshot date.
- Round money to 2 decimals. Give computed columns clear aliases.
- Exclude void invoices from revenue and receivables unless asked otherwise.
- Return only the SQL inside a ```sql code block."""

BASELINE_RULES = """Return one SQLite SELECT statement inside a ```sql code block, with no explanation."""


@dataclass
class FewShot:
    question: str
    sql: str


def load_few_shot(path) -> list[FewShot]:  # noqa: ANN001
    return [FewShot(e["question"], e["sql"].strip()) for e in yaml.safe_load(path.read_text())]


def pick_examples(question: str, pool: list[FewShot], k: int) -> list[FewShot]:
    """Matched few-shot: rank examples by token overlap with the question."""
    q = set(_tokens(question))
    scored = sorted(pool, key=lambda ex: len(q & set(_tokens(ex.question + " " + ex.sql))), reverse=True)
    return scored[:k]


def build_prompt(
    question: str,
    catalog: SchemaCatalog,
    tables: list[str] | None,
    *,
    descriptions: bool,
    values: bool,
    examples: list[FewShot],
) -> str:
    parts = []
    if descriptions:
        parts.append(f"Dataset notes: {catalog.notes}")
    parts.append("Schema:\n" + catalog.render(tables, descriptions=descriptions, values=values))
    if examples:
        shots = "\n\n".join(f"Question: {ex.question}\n```sql\n{ex.sql}\n```" for ex in examples)
        parts.append("Examples:\n" + shots)
    parts.append(RULES if descriptions else BASELINE_RULES)
    parts.append(f"Question: {question}")
    return "\n\n".join(parts)


def build_repair_prompt(original_prompt: str, sql: str, problem: str) -> str:
    return (
        f"{original_prompt}\n\nYour previous query was:\n```sql\n{sql}\n```\n"
        f"Problem: {problem}\n"
        "Fix the query. If you are confident the previous query is already correct, return it unchanged. "
        "Return only the SQL inside a ```sql code block."
    )
