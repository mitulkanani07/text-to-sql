import pytest

from core.sql_guard import UnsafeSQLError, extract_sql, validate
from eval.compare import results_match


def test_extra_columns_and_order_ignored():
    gold = [("Marketing",), ("Engineering",)]
    gen = [("Engineering", 12.5), ("Marketing", 30.0)]
    assert results_match(gold, gen)[0]


def test_ordered_questions_check_order():
    gold = [("2025-01", 1.0), ("2025-02", 2.0)]
    assert not results_match(gold, list(reversed(gold)), ordered=True)[0]
    assert results_match(gold, list(reversed(gold)), ordered=False)[0]


def test_rounding_tolerance_and_numeric_strings():
    assert results_match([(44.66,)], [(44.7,)])[0]
    assert results_match([("2025", 10.0)], [(2025, 10.004)])[0]
    assert not results_match([(100.0,)], [(101.0,)])[0]


def test_wrong_values_fail():
    assert not results_match([("a",), ("b",)], [("a",), ("c",)])[0]
    assert not results_match([("a",)], [("a",), ("b",)])[0]


@pytest.mark.parametrize("sql", [
    "DELETE FROM invoices", "UPDATE invoices SET status = 'paid'", "DROP TABLE invoices",
    "SELECT 1; DROP TABLE invoices", "PRAGMA table_info(invoices)", "ATTACH 'x.db' AS x",
    "INSERT INTO departments(name) VALUES ('x')", "",
])
def test_guard_blocks_non_select(sql):
    with pytest.raises(UnsafeSQLError):
        validate(sql, 100)


def test_guard_adds_limit_but_keeps_existing():
    assert validate("SELECT * FROM invoices", 100).sql.endswith("LIMIT 100")
    assert validate("SELECT * FROM invoices LIMIT 5", 100).sql == "SELECT * FROM invoices LIMIT 5"


@pytest.mark.parametrize("limit", ["999999", "-1", "10 * 1000"])
def test_guard_caps_limits_above_the_maximum(limit):
    assert validate(f"SELECT * FROM invoices LIMIT {limit}", 100).sql.endswith("LIMIT 100")


def test_extract_sql_from_fenced_reply():
    assert extract_sql("Sure!\n```sql\nSELECT 1;\n```") == "SELECT 1"
