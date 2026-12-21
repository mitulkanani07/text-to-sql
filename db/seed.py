"""Generate the synthetic finance database (db/finance.db) and the human-readable schema.md.

Deterministic: a fixed random seed means the same data on every run, so the gold
answers in eval/questions.yaml stay stable.

    python -m db.seed
"""
from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import yaml
from faker import Faker

DB_DIR = Path(__file__).resolve().parent
DB_PATH = DB_DIR / "finance.db"
SCHEMA_SQL = DB_DIR / "schema.sql"
DICTIONARY = DB_DIR / "data_dictionary.yaml"
SCHEMA_MD = DB_DIR / "schema.md"

SEED = 42
START = date(2025, 1, 1)
SNAPSHOT = date(2026, 12, 15)  # statuses are computed as of this date

DEPARTMENTS = ["Sales", "Marketing", "Engineering", "Finance", "Operations", "Human Resources", "Customer Support"]

ACCOUNTS = [
    ("1000", "Cash", "asset"),
    ("1100", "Accounts Receivable", "asset"),
    ("2000", "Accounts Payable", "liability"),
    ("3000", "Owner's Equity", "equity"),
    ("4000", "Software Revenue", "revenue"),
    ("4100", "Services Revenue", "revenue"),
    ("4200", "Hardware Revenue", "revenue"),
    ("4300", "Support Revenue", "revenue"),
    ("6000", "Cloud Hosting", "expense"),
    ("6100", "Software Subscriptions", "expense"),
    ("6200", "Travel", "expense"),
    ("6300", "Meals", "expense"),
    ("6400", "Marketing", "expense"),
    ("6500", "Office Supplies", "expense"),
    ("6600", "Training", "expense"),
    ("6700", "Equipment", "expense"),
    ("6800", "Rent", "expense"),
    ("6900", "Utilities", "expense"),
    ("7000", "Consulting", "expense"),
]

PRODUCTS = [
    ("Analytics Platform - Starter", "Software", 1200.0),
    ("Analytics Platform - Pro", "Software", 4800.0),
    ("Analytics Platform - Enterprise", "Software", 18000.0),
    ("Data Connector Pack", "Software", 900.0),
    ("Forecasting Add-on", "Software", 2400.0),
    ("Implementation Package", "Services", 7500.0),
    ("Custom Integration (per day)", "Services", 1400.0),
    ("Training Workshop", "Services", 2200.0),
    ("Data Migration", "Services", 5200.0),
    ("Edge Gateway Device", "Hardware", 3100.0),
    ("Sensor Kit", "Hardware", 650.0),
    ("Standard Support (annual)", "Support", 1500.0),
    ("Premium Support (annual)", "Support", 6000.0),
    ("Dedicated Success Manager", "Support", 9000.0),
]

SEGMENTS = {"Enterprise": 0.2, "Mid-Market": 0.35, "SMB": 0.45}
INDUSTRIES = ["Retail", "Manufacturing", "Healthcare", "Financial Services", "Logistics", "Education", "Media", "Energy"]
COUNTRIES = {"United States": 0.55, "Canada": 0.1, "United Kingdom": 0.12, "Germany": 0.08, "Australia": 0.07, "India": 0.08}

# vendor category -> (expense account name, used for bills?, used for card expenses?)
VENDOR_CATEGORIES = {
    "Cloud Hosting": (True, False),
    "Software Subscriptions": (True, True),
    "Travel": (False, True),
    "Meals": (False, True),
    "Marketing": (True, True),
    "Office Supplies": (False, True),
    "Training": (False, True),
    "Equipment": (True, True),
    "Rent": (True, False),
    "Utilities": (True, False),
    "Consulting": (True, False),
}

# Typical monthly spend profile per department (card expenses + bills), drives budgets.
DEPT_SPEND = {
    "Sales": 26000, "Marketing": 34000, "Engineering": 52000, "Finance": 12000,
    "Operations": 30000, "Human Resources": 9000, "Customer Support": 14000,
}


def month_starts(start: date, end: date) -> list[date]:
    out, d = [], date(start.year, start.month, 1)
    while d <= end:
        out.append(d)
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return out


def rand_date(rng: random.Random, lo: date, hi: date) -> date:
    return lo + timedelta(days=rng.randint(0, max((hi - lo).days, 0)))


def weighted(rng: random.Random, weights: dict[str, float]) -> str:
    return rng.choices(list(weights), weights=list(weights.values()))[0]


def build(conn: sqlite3.Connection) -> dict[str, int]:
    rng = random.Random(SEED)
    np_rng = np.random.default_rng(SEED)
    fake = Faker()
    Faker.seed(SEED)

    cur = conn.cursor()
    months = month_starts(START, SNAPSHOT)

    # --- reference tables -------------------------------------------------
    cur.executemany("INSERT INTO departments(department_id, name) VALUES (?, ?)",
                    list(enumerate(DEPARTMENTS, start=1)))
    dept_id = {name: i for i, name in enumerate(DEPARTMENTS, start=1)}

    cur.executemany("INSERT INTO accounts(account_id, code, name, type) VALUES (?, ?, ?, ?)",
                    [(i, c, n, t) for i, (c, n, t) in enumerate(ACCOUNTS, start=1)])
    acct = {n: i for i, (_, n, _) in enumerate(ACCOUNTS, start=1)}

    cur.executemany("INSERT INTO products(product_id, name, category, list_price) VALUES (?, ?, ?, ?)",
                    [(i, n, c, p) for i, (n, c, p) in enumerate(PRODUCTS, start=1)])

    # --- customers ----------------------------------------------------------
    customers = []
    used_names: set[str] = set()
    for cid in range(1, 61):
        name = fake.company()
        while name in used_names:
            name = fake.company()
        used_names.add(name)
        # most customers exist from the start; some are onboarded over time
        created = START - timedelta(days=rng.randint(30, 700)) if rng.random() < 0.55 else rand_date(rng, START, SNAPSHOT - timedelta(days=60))
        customers.append((cid, name, weighted(rng, SEGMENTS), rng.choice(INDUSTRIES), weighted(rng, COUNTRIES), created.isoformat()))
    cur.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?)", customers)

    # --- vendors ------------------------------------------------------------
    vendors = []
    vid = 0
    vendor_names: set[str] = set()
    for category in VENDOR_CATEGORIES:
        for _ in range(3 if category not in ("Rent", "Utilities") else 2):
            vid += 1
            name = fake.company()
            while name in vendor_names or name in used_names:
                name = fake.company()
            vendor_names.add(name)
            vendors.append((vid, name, category, weighted(rng, COUNTRIES)))
    cur.executemany("INSERT INTO vendors VALUES (?, ?, ?, ?)", vendors)
    vendors_by_cat: dict[str, list[int]] = {}
    for v_id, _, cat, _ in vendors:
        vendors_by_cat.setdefault(cat, []).append(v_id)

    ledger: list[tuple] = []

    def post(account: str, d: date, amount: float, direction: str, source_type: str, source_id: int, memo: str) -> None:
        ledger.append((acct[account], d.isoformat(), round(amount, 2), direction, source_type, source_id, memo))

    # --- invoices, items, payments ----------------------------------------
    seg_size = {"Enterprise": (2, 5, 3.0), "Mid-Market": (1, 4, 1.6), "SMB": (1, 3, 1.0)}
    seg_rate = {"Enterprise": 1.7, "Mid-Market": 1.15, "SMB": 0.75}  # invoices per month
    late_payer = {c[0]: rng.random() < 0.15 for c in customers}

    inv_rows, item_rows, pay_rows = [], [], []
    invoice_id = item_id = payment_id = 0
    per_year_counter: dict[int, int] = {}

    for m_idx, m in enumerate(months):
        growth = 1 + 0.025 * m_idx                       # steady growth
        seasonal = 1.25 if m.month in (11, 12) else (0.85 if m.month in (7, 8) else 1.0)
        month_end = min(date(m.year + (m.month == 12), m.month % 12 + 1, 1) - timedelta(days=1), SNAPSHOT)
        for cid, _, segment, _, _, created in customers:
            if date.fromisoformat(created) > month_end:
                continue
            n = np_rng.poisson(seg_rate[segment] * growth * seasonal * 0.85)
            for _ in range(n):
                issue = rand_date(rng, max(m, date.fromisoformat(created)), month_end)
                invoice_id += 1
                per_year_counter[issue.year] = per_year_counter.get(issue.year, 0) + 1
                number = f"INV-{issue.year}-{per_year_counter[issue.year]:05d}"
                terms = 45 if segment == "Enterprise" else 30
                due = issue + timedelta(days=terms)

                lo, hi, qty_mult = seg_size[segment]
                lines = rng.sample(range(1, len(PRODUCTS) + 1), rng.randint(lo, hi))
                total = 0.0
                rev_by_cat: dict[str, float] = {}
                for pid in lines:
                    _, cat, list_price = PRODUCTS[pid - 1]
                    qty = max(1, int(round(rng.randint(1, 4) * qty_mult))) if cat != "Support" else 1
                    discount = rng.choice([0, 0, 0, 0.05, 0.1, 0.15]) if segment != "SMB" else rng.choice([0, 0, 0.05])
                    unit = round(list_price * (1 - discount), 2)
                    line_total = round(qty * unit, 2)
                    item_id += 1
                    item_rows.append((item_id, invoice_id, pid, qty, unit, line_total))
                    total += line_total
                    rev_by_cat[cat] = rev_by_cat.get(cat, 0) + line_total
                total = round(total, 2)

                # payment behaviour
                if rng.random() < 0.03:
                    status = "void"
                    inv_rows.append((invoice_id, number, cid, issue.isoformat(), due.isoformat(), status, total))
                    continue

                payments_for_inv: list[tuple[date, float]] = []
                late = late_payer[cid]
                roll = rng.random()
                if roll < (0.55 if late else 0.82):        # pays in full (maybe late)
                    delay = rng.randint(-20, 60 if late else 15)
                    pay_d = due + timedelta(days=delay)
                    if rng.random() < 0.2:                 # split into two payments
                        first = round(total * rng.choice([0.3, 0.4, 0.5]), 2)
                        payments_for_inv += [(pay_d - timedelta(days=rng.randint(10, 25)), first), (pay_d, round(total - first, 2))]
                    else:
                        payments_for_inv.append((pay_d, total))
                elif roll < (0.8 if late else 0.93):       # partial payment only
                    pay_d = due + timedelta(days=rng.randint(-15, 20))
                    payments_for_inv.append((pay_d, round(total * rng.choice([0.25, 0.4, 0.5, 0.6]), 2)))
                # else: no payment at all

                # Collections: most old shortfalls were eventually chased down and paid.
                if due < SNAPSHOT - timedelta(days=120) and rng.random() < 0.75:
                    paid_so_far = round(sum(a for _, a in payments_for_inv), 2)
                    if paid_so_far < total:
                        payments_for_inv.append((due + timedelta(days=rng.randint(45, 110)), round(total - paid_so_far, 2)))

                payments_for_inv = [(d, a) for d, a in payments_for_inv if issue < d <= SNAPSHOT]
                paid = round(sum(a for _, a in payments_for_inv), 2)
                if paid >= total - 0.005:
                    status = "paid"
                elif due < SNAPSHOT:
                    status = "overdue"
                elif paid > 0:
                    status = "partially_paid"
                else:
                    status = "unpaid"
                inv_rows.append((invoice_id, number, cid, issue.isoformat(), due.isoformat(), status, total))

                post("Accounts Receivable", issue, total, "debit", "invoice", invoice_id, f"Invoice {number}")
                for cat, amt in rev_by_cat.items():
                    post(f"{cat} Revenue", issue, amt, "credit", "invoice", invoice_id, f"Invoice {number}")
                for d, a in payments_for_inv:
                    payment_id += 1
                    method = rng.choices(["bank_transfer", "ach", "credit_card", "check"], weights=[0.45, 0.3, 0.15, 0.1])[0]
                    pay_rows.append((payment_id, invoice_id, d.isoformat(), a, method))
                    post("Cash", d, a, "debit", "payment", payment_id, f"Payment for {number}")
                    post("Accounts Receivable", d, a, "credit", "payment", payment_id, f"Payment for {number}")

    cur.executemany("INSERT INTO invoices VALUES (?, ?, ?, ?, ?, ?, ?)", inv_rows)
    cur.executemany("INSERT INTO invoice_items VALUES (?, ?, ?, ?, ?, ?)", item_rows)
    cur.executemany("INSERT INTO payments VALUES (?, ?, ?, ?, ?)", pay_rows)

    # --- bills (AP) ---------------------------------------------------------
    bill_rows = []
    bill_id = 0
    recurring = {  # category -> (department, monthly base amount)
        "Cloud Hosting": ("Engineering", 21000), "Rent": ("Operations", 16500), "Utilities": ("Operations", 2400),
        "Software Subscriptions": ("Engineering", 6500),
    }
    occasional = {  # category -> (departments, typical amount, probability per month)
        "Consulting": (["Finance", "Operations", "Human Resources", "Engineering"], 9000, 0.6),
        "Marketing": (["Marketing"], 14000, 0.8),
        "Equipment": (["Engineering", "Operations", "Customer Support"], 7000, 0.4),
    }
    for m_idx, m in enumerate(months):
        growth = 1 + 0.015 * m_idx
        specs = [(cat, dept, base * growth * rng.uniform(0.9, 1.12)) for cat, (dept, base) in recurring.items()]
        for cat, (depts, base, p) in occasional.items():
            for dept in depts:
                if rng.random() < p:
                    specs.append((cat, dept, base * rng.uniform(0.5, 1.6)))
        for cat, dept, amount in specs:
            bill_date = rand_date(rng, m, m + timedelta(days=12))
            if bill_date > SNAPSHOT:
                continue
            bill_id += 1
            due = bill_date + timedelta(days=30)
            amount = round(amount, 2)
            pay_delay = rng.choice([-10, -5, 0, 3, 8, 20, 45])
            paid_date = due + timedelta(days=pay_delay)
            if paid_date <= SNAPSHOT and rng.random() > 0.04:
                status, paid = "paid", paid_date.isoformat()
            else:
                status, paid = ("overdue" if due < SNAPSHOT else "unpaid"), None
            vendor = rng.choice(vendors_by_cat[cat])
            bill_rows.append((bill_id, f"BILL-{bill_id:05d}", vendor, dept_id[dept], bill_date.isoformat(), due.isoformat(), amount, status, paid))
            post(cat, bill_date, amount, "debit", "bill", bill_id, f"Bill BILL-{bill_id:05d}")
            post("Accounts Payable", bill_date, amount, "credit", "bill", bill_id, f"Bill BILL-{bill_id:05d}")
            if paid:
                post("Accounts Payable", date.fromisoformat(paid), amount, "debit", "bill_payment", bill_id, f"Paid BILL-{bill_id:05d}")
                post("Cash", date.fromisoformat(paid), amount, "credit", "bill_payment", bill_id, f"Paid BILL-{bill_id:05d}")
    cur.executemany("INSERT INTO bills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", bill_rows)

    # --- card expenses ------------------------------------------------------
    card_cats = [c for c, (_, card) in VENDOR_CATEGORIES.items() if card]
    dept_mix = {  # department -> category weights
        "Sales": {"Travel": 5, "Meals": 4, "Software Subscriptions": 1, "Office Supplies": 1, "Training": 1},
        "Marketing": {"Marketing": 6, "Travel": 2, "Meals": 2, "Software Subscriptions": 2},
        "Engineering": {"Software Subscriptions": 4, "Equipment": 3, "Training": 2, "Travel": 1},
        "Finance": {"Software Subscriptions": 2, "Training": 2, "Office Supplies": 2, "Meals": 1},
        "Operations": {"Office Supplies": 4, "Equipment": 3, "Travel": 1},
        "Human Resources": {"Training": 4, "Meals": 2, "Office Supplies": 2},
        "Customer Support": {"Software Subscriptions": 2, "Training": 2, "Travel": 1, "Meals": 1},
    }
    avg_amount = {"Travel": 900, "Meals": 120, "Software Subscriptions": 450, "Office Supplies": 180,
                  "Training": 700, "Equipment": 1300, "Marketing": 1600}
    exp_rows = []
    expense_id = 0
    for m_idx, m in enumerate(months):
        month_end = min(date(m.year + (m.month == 12), m.month % 12 + 1, 1) - timedelta(days=1), SNAPSHOT)
        for dept, mix in dept_mix.items():
            count = np_rng.poisson(14 * (1 + 0.01 * m_idx))
            for _ in range(count):
                cat = weighted(rng, mix)
                assert cat in card_cats
                amount = round(float(np_rng.lognormal(np.log(avg_amount[cat]), 0.55)), 2)
                d = rand_date(rng, m, month_end)
                expense_id += 1
                vendor = rng.choice(vendors_by_cat[cat]) if rng.random() < 0.8 else None
                method = "corporate_card" if rng.random() < 0.8 else "reimbursement"
                exp_rows.append((expense_id, dept_id[dept], vendor, d.isoformat(), cat, amount, method))
                post(cat, d, amount, "debit", "expense", expense_id, f"{cat} expense")
                post("Cash", d, amount, "credit", "expense", expense_id, f"{cat} expense")
    cur.executemany("INSERT INTO expenses VALUES (?, ?, ?, ?, ?, ?, ?)", exp_rows)

    # --- budgets: close to actual spend, so some months run over ------------
    spend = {(r[1], r[3][:7]): 0.0 for r in exp_rows}
    for r in exp_rows:
        spend[(r[1], r[3][:7])] = spend.get((r[1], r[3][:7]), 0) + r[5]
    for r in bill_rows:
        spend[(r[3], r[4][:7])] = spend.get((r[3], r[4][:7]), 0) + r[6]
    budget_rows = []
    budget_id = 0
    for m in months:
        for dept in DEPARTMENTS:
            d_id = dept_id[dept]
            actual = spend.get((d_id, m.strftime("%Y-%m")), DEPT_SPEND[dept])
            bias = {"Marketing": 0.88, "Engineering": 0.92}.get(dept, 1.0)  # chronic over-spenders
            planned = round(max(actual, 1000) * rng.uniform(0.85, 1.2) * bias / 500) * 500
            budget_id += 1
            budget_rows.append((budget_id, d_id, m.isoformat(), float(planned)))
    cur.executemany("INSERT INTO budgets VALUES (?, ?, ?, ?)", budget_rows)

    # --- ledger ------------------------------------------------------------
    ledger.sort(key=lambda r: r[1])
    cur.executemany(
        "INSERT INTO transactions(account_id, txn_date, amount, direction, source_type, source_id, memo) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ledger,
    )
    conn.commit()
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in
            ["customers", "products", "invoices", "invoice_items", "payments", "vendors", "bills",
             "expenses", "budgets", "departments", "accounts", "transactions"]}


def write_schema_md(conn: sqlite3.Connection) -> None:
    """Render the data dictionary plus live value lists as Markdown for humans."""
    dd = yaml.safe_load(DICTIONARY.read_text())
    lines = ["# Data dictionary", "", "_Generated by `python -m db.seed`. Edit `db/data_dictionary.yaml`, not this file._", "",
             dd["dataset_notes"].strip(), ""]
    for table, spec in dd["tables"].items():
        count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        lines += [f"## `{table}` ({count:,} rows)", "", spec["description"], "", "| Column | Description |", "|---|---|"]
        for col, desc in spec["columns"].items():
            values = ""
            col_type = next(r[2] for r in conn.execute(f"PRAGMA table_info({table})") if r[1] == col)
            if col_type == "TEXT":
                distinct = [r[0] for r in conn.execute(f"SELECT DISTINCT {col} FROM {table} WHERE {col} IS NOT NULL ORDER BY 1 LIMIT 21")]
                if len(distinct) <= 20 and not col.endswith(("name", "number", "memo")):
                    values = " Values: " + ", ".join(f"`{v}`" for v in distinct)
            lines.append(f"| `{col}` | {' '.join(str(desc).split())}{values} |")
        lines.append("")
    SCHEMA_MD.write_text("\n".join(lines))


def check_consistency(conn: sqlite3.Connection) -> None:
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    assert q("""SELECT COUNT(*) FROM invoices i JOIN (SELECT invoice_id, ROUND(SUM(line_total),2) s FROM invoice_items GROUP BY 1) t
                USING(invoice_id) WHERE ABS(t.s - i.total_amount) > 0.01""") == 0, "items != invoice total"
    assert q("""SELECT COUNT(*) FROM invoices i JOIN (SELECT invoice_id, SUM(amount) s FROM payments GROUP BY 1) p
                USING(invoice_id) WHERE p.s > i.total_amount + 0.01""") == 0, "overpaid invoice"
    assert q("SELECT COUNT(*) FROM payments p JOIN invoices i USING(invoice_id) WHERE i.status = 'void'") == 0, "payment on void"
    assert q("""SELECT ROUND(SUM(CASE direction WHEN 'debit' THEN amount ELSE -amount END), 2) FROM transactions""") == 0, "ledger unbalanced"
    assert q("SELECT COUNT(*) FROM bills WHERE (status = 'paid') <> (paid_date IS NOT NULL)") == 0, "bill paid_date mismatch"


def main() -> None:
    if DB_PATH.exists():
        DB_PATH.unlink()
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA_SQL.read_text())
    counts = build(conn)
    check_consistency(conn)
    write_schema_md(conn)
    conn.execute("VACUUM")
    conn.close()
    print(f"Wrote {DB_PATH.relative_to(DB_DIR.parent)}")
    for t, n in counts.items():
        print(f"  {t:<14} {n:>7,}")


if __name__ == "__main__":
    main()
