"""SQL safety layer: only a single read-only SELECT may reach the database.

Three independent defences:
1. Parse with sqlglot and reject anything that is not one SELECT (or WITH ... SELECT / UNION).
2. Open SQLite read-only (mode=ro) and install an authorizer that denies every non-read action.
3. A progress handler cancels queries that run past the timeout (e.g. accidental cross joins).
"""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

import sqlglot
from sqlglot import exp

FORBIDDEN_NODES = tuple(
    getattr(exp, name) for name in (
        "Insert", "Update", "Delete", "Drop", "Create", "Alter", "Command", "Pragma", "Attach",
        "Detach", "Merge", "Transaction", "Commit", "Rollback", "Set", "Use", "Copy", "TruncateTable", "Analyze",
    ) if hasattr(exp, name)
)
ALLOWED_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)


class UnsafeSQLError(ValueError):
    """Raised when generated SQL is not a single read-only query."""


@dataclass
class GuardedSQL:
    sql: str            # what will be executed (with LIMIT applied)
    limit_added: bool


def extract_sql(text: str) -> str:
    """Pull SQL out of a model reply that may contain ``` fences or chatter."""
    fence = re.search(r"```(?:sql|sqlite)?\s*(.*?)```", text, re.S | re.I)
    sql = fence.group(1) if fence else text
    sql = sql.strip()
    # Drop a leading "SQL:" label if present.
    sql = re.sub(r"^\s*sql\s*:\s*", "", sql, flags=re.I)
    return sql.strip().rstrip(";").strip()


def validate(sql: str, max_rows: int) -> GuardedSQL:
    if not sql:
        raise UnsafeSQLError("Empty SQL.")
    try:
        statements = [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]
    except sqlglot.errors.ParseError as e:
        raise UnsafeSQLError(f"SQL could not be parsed: {str(e).splitlines()[0]}") from e
    if len(statements) != 1:
        raise UnsafeSQLError(f"Expected exactly one statement, got {len(statements)}.")
    tree = statements[0]
    if not isinstance(tree, ALLOWED_ROOTS):
        raise UnsafeSQLError(f"Only SELECT queries are allowed (got {tree.key.upper()}).")
    bad = next(iter(tree.find_all(*FORBIDDEN_NODES)), None)
    if bad is not None:
        raise UnsafeSQLError(f"Forbidden operation inside query: {bad.key.upper()}.")

    # Enforce a row cap. Wrap rather than edit, so an existing (smaller) LIMIT is preserved.
    # Anything that is not a plain number within the cap (LIMIT 999999, LIMIT -1) is wrapped too.
    limit = tree.args.get("limit")
    value = limit.expression if limit is not None else None
    if isinstance(tree, exp.Select) and isinstance(value, exp.Literal) and value.is_int and int(value.this) <= max_rows:
        return GuardedSQL(sql=sql, limit_added=False)
    return GuardedSQL(sql=f"SELECT * FROM (\n{sql}\n) LIMIT {int(max_rows)}", limit_added=True)


_READ_ACTIONS = {
    sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE,
}


def _authorizer(action, arg1, arg2, dbname, source):  # noqa: ANN001
    return sqlite3.SQLITE_OK if action in _READ_ACTIONS else sqlite3.SQLITE_DENY


def connect_readonly(db_path: Path, authorize: bool = True) -> sqlite3.Connection:
    """Read-only connection. `authorize=False` is only for trusted metadata reads (PRAGMA)."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, check_same_thread=False)
    if authorize:
        conn.set_authorizer(_authorizer)
    return conn


def execute(conn: sqlite3.Connection, sql: str, timeout_s: float) -> tuple[list[str], list[tuple]]:
    deadline = time.monotonic() + timeout_s
    conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
    try:
        cur = conn.execute(sql)
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description or []]
        return cols, rows
    except sqlite3.OperationalError as e:
        if "interrupted" in str(e):
            raise TimeoutError(f"Query exceeded {timeout_s:.0f}s and was cancelled.") from e
        raise
    finally:
        conn.set_progress_handler(None, 0)
