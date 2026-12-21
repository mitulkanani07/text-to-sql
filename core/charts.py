"""Pick a chart from the shape of a result set.

- date-like column + numeric column(s)  -> line
- one category column + numeric column  -> bar
- two numeric columns                    -> scatter
- otherwise                              -> table only
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import pandas as pd
import plotly.express as px

DATE_RE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$|^\d{4}-Q[1-4]$")
DATE_NAME_HINTS = ("date", "month", "year", "quarter", "week", "period", "day")
ID_SUFFIXES = ("_id", "id")


@dataclass
class ChartSpec:
    kind: str            # line | bar | scatter | none
    x: str | None = None
    y: list[str] | None = None
    reason: str = ""


def _is_numeric(s: pd.Series) -> bool:
    return pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s)


def _is_date_like(name: str, s: pd.Series) -> bool:
    sample = s.dropna().astype(str).head(20)
    if sample.empty:
        return False
    if sample.map(lambda v: bool(DATE_RE.match(v))).all():
        return True
    return any(h in name.lower() for h in DATE_NAME_HINTS) and not _is_numeric(s)


def choose_chart(df: pd.DataFrame) -> ChartSpec:
    if df.empty or len(df) < 2 or df.shape[1] < 2:
        return ChartSpec("none", reason="Need at least 2 rows and 2 columns.")
    numeric = [c for c in df.columns if _is_numeric(df[c]) and not str(c).lower().endswith(ID_SUFFIXES)]
    dates = [c for c in df.columns if c not in numeric and _is_date_like(str(c), df[c])]
    # A numeric "year" column (e.g. 2025) is a time axis, not a measure.
    for c in list(numeric):
        if str(c).lower() in ("year", "yr") and len(numeric) > 1:
            numeric.remove(c)
            dates.append(c)
    categories = [c for c in df.columns if c not in numeric and c not in dates]

    if dates and numeric:
        if len(df) <= 3:   # e.g. 2025 vs 2026: bars read better than a 2-point line
            return ChartSpec("bar", dates[0], numeric[:1], "Few time periods + numeric measure.")
        return ChartSpec("line", dates[0], numeric[:3], "Time column + numeric measure.")
    if categories and numeric and df[categories[0]].nunique() <= 40:
        return ChartSpec("bar", categories[0], numeric[:1], "Category + numeric measure.")
    if len(numeric) >= 2 and not categories:
        return ChartSpec("scatter", numeric[0], [numeric[1]], "Two numeric columns.")
    return ChartSpec("none", reason="No clear chart shape; showing the table only.")


def render(df: pd.DataFrame, spec: ChartSpec):  # noqa: ANN201 - returns a plotly Figure or None
    if spec.kind == "none":
        return None
    if spec.kind == "line":
        data = df.sort_values(spec.x)
        fig = px.line(data, x=spec.x, y=spec.y, markers=True)
    elif spec.kind == "bar":
        data = df.sort_values(spec.y[0], ascending=False) if len(df) > 12 else df
        fig = px.bar(data, x=spec.x, y=spec.y[0])
    else:
        fig = px.scatter(df, x=spec.x, y=spec.y[0])
    fig.update_layout(margin=dict(l=10, r=10, t=30, b=10), height=380, legend_title_text="")
    return fig
