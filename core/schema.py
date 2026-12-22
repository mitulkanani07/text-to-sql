"""Schema catalog: table/column metadata, value grounding, and relevant-table selection.

Table selection = keyword score + embedding similarity, then a foreign-key closure
so the chosen tables can always be joined (bridge tables and lookup parents are added).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections import deque
from dataclasses import dataclass, field

import yaml

from core.config import Settings

STOPWORDS = set("""a an the of for in on by to and or with from per what which who how many much is are was were
did do does show list give me our we us each all any top most least total number count than over under
last this that these those between during month months year years quarter quarters week day days""".split())

LOW_CARDINALITY = 20

# Share of the best table's score a table needs to be selected. Embedding similarity alone is weak
# evidence, so a table with no keyword match has to score higher. Keep MIN_SCORE low: an extra table
# only costs tokens, but a missing one gives a wrong answer that looks right.
MIN_SCORE = 0.3
MIN_SCORE_NO_KEYWORD = 0.6


def _tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    out = []
    for w in words:
        if w in STOPWORDS or len(w) < 2:
            continue
        out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return out


@dataclass
class Column:
    name: str
    type: str
    description: str = ""
    pk: bool = False
    fk: str | None = None          # "table.column"
    values: list[str] | None = None
    value_range: tuple[str, str] | None = None


@dataclass
class Table:
    name: str
    description: str
    keywords: list[str]
    columns: list[Column]
    row_count: int
    fk_tables: set[str] = field(default_factory=set)
    related: list[str] = field(default_factory=list)

    def doc(self) -> str:
        cols = "; ".join(f"{c.name}: {c.description}" for c in self.columns)
        return f"{self.name}. {self.description} Keywords: {', '.join(self.keywords)}. Columns: {cols}"


@dataclass
class Selection:
    tables: list[str]
    scores: dict[str, dict[str, float]]   # table -> {keyword, embedding, combined}
    added_by_fk: list[str]
    used_embeddings: bool


class SchemaCatalog:
    def __init__(self, settings: Settings, conn: sqlite3.Connection, llm=None):  # noqa: ANN001
        self.settings = settings
        self.llm = llm
        dd = yaml.safe_load(settings.dictionary_path.read_text())
        self.notes = " ".join(dd["dataset_notes"].split())
        self.tables: dict[str, Table] = {}
        for name, spec in dd["tables"].items():
            info = conn.execute(f"PRAGMA table_info({name})").fetchall()
            fks = {r[3]: f"{r[2]}.{r[4]}" for r in conn.execute(f"PRAGMA foreign_key_list({name})")}
            cols = []
            for _, cname, ctype, _, _, pk in info:
                col = Column(cname, ctype, " ".join(str(spec["columns"].get(cname, "")).split()), bool(pk), fks.get(cname))
                if ctype == "TEXT" and not cname.endswith(("name", "number", "memo")):
                    vals = [r[0] for r in conn.execute(
                        f"SELECT DISTINCT {cname} FROM {name} WHERE {cname} IS NOT NULL ORDER BY 1 LIMIT {LOW_CARDINALITY + 1}")]
                    if len(vals) <= LOW_CARDINALITY:
                        col.values = vals
                if ctype == "DATE":
                    col.value_range = conn.execute(f"SELECT MIN({cname}), MAX({cname}) FROM {name}").fetchone()
                cols.append(col)
            count = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            self.tables[name] = Table(name, " ".join(spec["description"].split()), spec.get("keywords", []), cols, count,
                                      {v.split(".")[0] for v in fks.values()}, spec.get("related", []))
        self.graph: dict[str, set[str]] = {t: set() for t in self.tables}
        for t in self.tables.values():
            for parent in t.fk_tables:
                self.graph[t.name].add(parent)
                self.graph[parent].add(t.name)
        self._table_vectors: dict[str, list[float]] | None = None

    # ------------------------------------------------------------------ render
    def render(self, tables: list[str] | None = None, descriptions: bool = True, values: bool = True) -> str:
        names = tables or list(self.tables)
        blocks = []
        for name in names:
            t = self.tables[name]
            if not descriptions:
                cols = ", ".join(f"{c.name} {c.type}" + (" PRIMARY KEY" if c.pk else "")
                                 + (f" REFERENCES {c.fk}" if c.fk else "") for c in t.columns)
                blocks.append(f"{name}({cols})")
                continue
            lines = [f"TABLE {name}  -- {t.description} ({t.row_count:,} rows)"]
            for c in t.columns:
                tags = " PK" if c.pk else ""
                tags += f" FK -> {c.fk}" if c.fk else ""
                desc = f" -- {c.description}" if c.description else ""
                extra = ""
                if values and c.values is not None:
                    extra = " Values: " + ", ".join(f"'{v}'" for v in c.values) + "."
                if values and c.value_range:
                    extra = f" Range: {c.value_range[0]} to {c.value_range[1]}."
                lines.append(f"  {c.name} {c.type}{tags}{desc}{extra}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    # --------------------------------------------------------------- selection
    def _keyword_scores(self, question: str) -> dict[str, float]:
        q = set(_tokens(question))
        q_text = question.lower()
        scores = {}
        for t in self.tables.values():
            s = 0.0
            name_tokens = set(_tokens(t.name.replace("_", " ")))
            s += 3.0 * len(q & name_tokens)
            for kw in t.keywords:
                kw_tokens = _tokens(kw)
                if kw_tokens and (" " in kw and kw.lower() in q_text or set(kw_tokens) <= q):
                    s += 2.5
            col_tokens = set()
            for c in t.columns:
                if not c.name.endswith("_id"):
                    col_tokens |= set(_tokens(c.name.replace("_", " ")))
                for v in c.values or []:
                    if str(v).lower() in q_text and len(str(v)) > 3:
                        s += 2.0                      # question mentions a stored value
            s += 1.0 * len(q & col_tokens)
            s += 0.3 * len(q & set(_tokens(t.description)))
            scores[t.name] = s
        return scores

    def _embedding_scores(self, question: str) -> dict[str, float] | None:
        if self.llm is None or not self.llm.available:
            return None
        try:
            if self._table_vectors is None:
                self._table_vectors = self._load_table_vectors()
            qv = self.llm.embed([question], task_type="RETRIEVAL_QUERY")[0]
        except Exception:  # noqa: BLE001 - retrieval must degrade gracefully
            return None
        return {name: _cosine(qv, v) for name, v in self._table_vectors.items()}

    def _load_table_vectors(self) -> dict[str, list[float]]:
        docs = {name: t.doc() for name, t in self.tables.items()}
        key = hashlib.sha256((self.settings.gemini_embedding_model + json.dumps(docs, sort_keys=True)).encode()).hexdigest()
        path = self.settings.embedding_cache_path
        if path.exists():
            cached = json.loads(path.read_text())
            if cached.get("key") == key:
                return cached["vectors"]
        vectors = self.llm.embed(list(docs.values()), task_type="RETRIEVAL_DOCUMENT")
        out = dict(zip(docs, vectors))
        path.write_text(json.dumps({"key": key, "vectors": out}))
        return out

    def select_tables(self, question: str, max_tables: int = 4) -> Selection:
        kw = self._keyword_scores(question)
        emb = self._embedding_scores(question)
        kw_max = max(kw.values()) or 1.0
        combined = {}
        scores = {}
        if emb:
            e_vals = list(emb.values())
            e_min, e_max = min(e_vals), max(e_vals)
        for name in self.tables:
            k = kw[name] / kw_max
            e = ((emb[name] - e_min) / (e_max - e_min or 1)) if emb else None
            c = 0.5 * k + 0.5 * e if emb else k
            combined[name] = c
            scores[name] = {"keyword": round(kw[name], 2), "embedding": round(emb[name], 3) if emb else None, "combined": round(c, 3)}

        ranked = sorted(combined, key=combined.get, reverse=True)
        best = combined[ranked[0]]
        top = [t for t in ranked[:max_tables]
               if combined[t] >= (MIN_SCORE if kw[t] > 0 else MIN_SCORE_NO_KEYWORD) * best] or ranked[:1]

        chosen = list(top)
        # Curated companions from the data dictionary (e.g. budgets -> expenses, bills).
        for t in top:
            for rel in self.tables[t].related:
                if rel not in chosen:
                    chosen.append(rel)
        anchors = list(chosen)
        # Foreign-key closure: bridge tables on the shortest join path between chosen tables.
        for i, a in enumerate(anchors):
            for b in anchors[i + 1:]:
                for node in self._path(a, b)[1:-1]:
                    if node not in chosen:
                        chosen.append(node)
        # Lookup parents (e.g. customers for invoices) so names/labels are always available.
        for t in list(chosen):
            for parent in sorted(self.tables[t].fk_tables):
                if parent not in chosen:
                    chosen.append(parent)
        added = [t for t in chosen if t not in top]  # companions, bridges and lookups
        return Selection(chosen, scores, added, emb is not None)

    def _path(self, a: str, b: str) -> list[str]:
        prev = {a: None}
        dq = deque([a])
        while dq:
            n = dq.popleft()
            if n == b:
                break
            for m in sorted(self.graph[n]):
                if m not in prev:
                    prev[m] = n
                    dq.append(m)
        if b not in prev:
            return [a, b]
        path, n = [], b
        while n is not None:
            path.append(n)
            n = prev[n]
        return path[::-1]


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0
