"""Execution-accuracy comparison: does the generated result match the gold result?

Rules (documented in the README):
- Every gold column must be matched by some generated column with the same values;
  extra generated columns are allowed (e.g. showing a total next to a name).
- Row order is ignored unless the question is marked ordered.
- Numbers match within 0.01 or 0.1% (so ROUND(x, 1) vs ROUND(x, 2) does not fail);
  numeric strings such as '2025' are treated as numbers.
"""
from __future__ import annotations

from itertools import product


def _norm(v):  # noqa: ANN001, ANN202
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return round(float(v), 2)
    if isinstance(v, str):
        s = v.strip()
        try:
            return round(float(s), 2)
        except ValueError:
            return s.lower()
    return v


def _close(a, b) -> bool:  # noqa: ANN001
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) <= max(0.01, 0.001 * max(abs(a), abs(b)))
    return a == b


def _sort_key(row: tuple) -> tuple:
    return tuple((0, x) if isinstance(x, float) else (1, str(x)) for x in row)


def _rows_match(gold: list[tuple], gen: list[tuple], ordered: bool) -> bool:
    if len(gold) != len(gen):
        return False
    if not ordered:
        gold, gen = sorted(gold, key=_sort_key), sorted(gen, key=_sort_key)
    return all(all(_close(a, b) for a, b in zip(g, r)) for g, r in zip(gold, gen))


def results_match(gold_rows: list[tuple], gen_rows: list[tuple], ordered: bool = False) -> tuple[bool, str]:
    gold = [tuple(_norm(v) for v in r) for r in gold_rows]
    gen = [tuple(_norm(v) for v in r) for r in gen_rows]
    if len(gold) != len(gen):
        return False, f"Row count differs: expected {len(gold)}, got {len(gen)}."
    if not gold:
        return True, "Both empty."
    k, m = len(gold[0]), len(gen[0])
    if m < k:
        return False, f"Missing columns: expected at least {k}, got {m}."

    # Candidate generated columns for each gold column (same multiset of values).
    def col(rows, i):  # noqa: ANN001, ANN202
        return sorted((r[i] for r in rows), key=lambda x: _sort_key((x,)))

    candidates = []
    for gi in range(k):
        gcol = col(gold, gi)
        cands = [j for j in range(m) if all(_close(a, b) for a, b in zip(gcol, col(gen, j)))]
        if not cands:
            return False, f"No generated column matches gold column {gi + 1} (sample: {gold[0][gi]!r})."
        candidates.append(cands)

    # Try column assignments (tiny search: results have few columns).
    for assignment in product(*candidates):
        if len(set(assignment)) == k:
            projected = [tuple(r[j] for j in assignment) for r in gen]
            if _rows_match(gold, projected, ordered):
                return True, "Match."
    return False, "Columns match individually but rows do not line up" + (" (or wrong order)." if ordered else ".")
