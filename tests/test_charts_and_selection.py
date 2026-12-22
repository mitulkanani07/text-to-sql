import pandas as pd
import pytest

from core import sql_guard
from core.charts import choose_chart, number_formats, render
from core.config import get_settings
from core.schema import SchemaCatalog

OVER_BUDGET = "Which departments went over budget in Q3 2026?"


@pytest.mark.parametrize("gap_column", ["over_budget_amount", "variance", "overspend", "amount_over"])
def test_over_budget_question_charts_the_overspend(gap_column):
    df = pd.DataFrame({"department": ["Marketing", "Finance"], "total_budget": [47000.0, 52000.0],
                       "total_spend": [50828.95, 55224.38], gap_column: [3828.95, 3224.38]})
    assert choose_chart(df, OVER_BUDGET).y == [gap_column]


def test_over_budget_question_without_a_difference_column_compares_both():
    df = pd.DataFrame({"department": ["Marketing", "Finance"], "total_budget": [47000.0, 52000.0],
                       "total_spend": [50828.95, 55224.38]})
    spec = choose_chart(df, OVER_BUDGET)
    assert spec.y == ["total_budget", "total_spend"]
    assert len(render(df, spec).data) == 2
    assert choose_chart(df, "Total budget over time by department").y == ["total_budget"]


def test_first_measure_is_used_when_the_question_does_not_help():
    df = pd.DataFrame({"name": ["a", "b"], "total": [1.0, 2.0], "average": [3.0, 4.0]})
    assert choose_chart(df).y == ["total"]


def test_total_paid_is_a_measure_but_ids_are_not():
    df = pd.DataFrame({"vendor_id": [1, 2], "name": ["a", "b"], "total_paid": [10.0, 20.0]})
    spec = choose_chart(df, "Which vendors did we pay the most in 2026?")
    assert (spec.kind, spec.y) == ("bar", ["total_paid"])


def test_number_formats_skip_years_ids_and_small_numbers():
    df = pd.DataFrame({"year": [2025, 2026], "customer_id": [1001, 1002], "avg_days": [31.4, 28.2],
                       "revenue": [2537167.5, 12.0], "invoices": [1504, 3], "name": ["a", "b"]})
    assert number_formats(df) == {"revenue": "accounting", "invoices": "localized"}


@pytest.fixture
def catalog():
    settings = get_settings()
    conn = sql_guard.connect_readonly(settings.db_path, authorize=False)
    yield SchemaCatalog(settings, conn)
    conn.close()


def test_weak_embedding_match_does_not_pull_in_companion_tables(catalog, monkeypatch):
    # budgets has no keyword hit here; similarity alone used to add expenses, bills, departments and vendors.
    scores = dict.fromkeys(catalog.tables, 0.58) | {"budgets": 0.669, "invoices": 0.655, "accounts": 0.612}
    monkeypatch.setattr(catalog, "_embedding_scores", lambda q: scores)
    tables = catalog.select_tables("What was total revenue by month in 2026?").tables
    assert "invoices" in tables and not {"budgets", "expenses", "bills"} & set(tables)


def test_vendor_payments_question_keeps_bills(catalog, monkeypatch):
    # Without bills the model answers from employee expenses instead, which looks right but is wrong.
    scores = dict.fromkeys(catalog.tables, 0.58) | {"vendors": 0.70, "expenses": 0.678, "bills": 0.652}
    monkeypatch.setattr(catalog, "_embedding_scores", lambda q: scores)
    assert "bills" in catalog.select_tables("Which vendors did we pay the most in 2026?").tables
