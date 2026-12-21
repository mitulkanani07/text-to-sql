-- Synthetic finance / accounting schema (SQLite). All amounts are USD.
PRAGMA foreign_keys = ON;

CREATE TABLE departments (
    department_id INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE
);

CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    segment     TEXT NOT NULL,          -- Enterprise | Mid-Market | SMB
    industry    TEXT NOT NULL,
    country     TEXT NOT NULL,
    created_at  DATE NOT NULL
);

CREATE TABLE products (
    product_id INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    category   TEXT NOT NULL,           -- Software | Services | Hardware | Support
    list_price REAL NOT NULL
);

CREATE TABLE invoices (
    invoice_id     INTEGER PRIMARY KEY,
    invoice_number TEXT NOT NULL UNIQUE,
    customer_id    INTEGER NOT NULL REFERENCES customers(customer_id),
    issue_date     DATE NOT NULL,
    due_date       DATE NOT NULL,
    status         TEXT NOT NULL,       -- paid | partially_paid | unpaid | overdue | void
    total_amount   REAL NOT NULL
);

CREATE TABLE invoice_items (
    item_id    INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(invoice_id),
    product_id INTEGER NOT NULL REFERENCES products(product_id),
    quantity   INTEGER NOT NULL,
    unit_price REAL NOT NULL,
    line_total REAL NOT NULL
);

CREATE TABLE payments (
    payment_id   INTEGER PRIMARY KEY,
    invoice_id   INTEGER NOT NULL REFERENCES invoices(invoice_id),
    payment_date DATE NOT NULL,
    amount       REAL NOT NULL,
    method       TEXT NOT NULL          -- bank_transfer | ach | credit_card | check
);

CREATE TABLE vendors (
    vendor_id INTEGER PRIMARY KEY,
    name      TEXT NOT NULL,
    category  TEXT NOT NULL,
    country   TEXT NOT NULL
);

CREATE TABLE bills (
    bill_id     INTEGER PRIMARY KEY,
    bill_number TEXT NOT NULL UNIQUE,
    vendor_id   INTEGER NOT NULL REFERENCES vendors(vendor_id),
    department_id INTEGER NOT NULL REFERENCES departments(department_id),
    bill_date   DATE NOT NULL,
    due_date    DATE NOT NULL,
    amount      REAL NOT NULL,
    status      TEXT NOT NULL,          -- paid | unpaid | overdue
    paid_date   DATE                    -- NULL unless status = 'paid'
);

CREATE TABLE expenses (
    expense_id     INTEGER PRIMARY KEY,
    department_id  INTEGER NOT NULL REFERENCES departments(department_id),
    vendor_id      INTEGER REFERENCES vendors(vendor_id),
    expense_date   DATE NOT NULL,
    category       TEXT NOT NULL,
    amount         REAL NOT NULL,
    payment_method TEXT NOT NULL        -- corporate_card | reimbursement
);

CREATE TABLE budgets (
    budget_id     INTEGER PRIMARY KEY,
    department_id INTEGER NOT NULL REFERENCES departments(department_id),
    month         DATE NOT NULL,        -- first day of month, e.g. 2026-03-01
    amount        REAL NOT NULL,
    UNIQUE (department_id, month)
);

CREATE TABLE accounts (
    account_id INTEGER PRIMARY KEY,
    code       TEXT NOT NULL UNIQUE,
    name       TEXT NOT NULL,
    type       TEXT NOT NULL            -- asset | liability | equity | revenue | expense
);

CREATE TABLE transactions (
    txn_id      INTEGER PRIMARY KEY,
    account_id  INTEGER NOT NULL REFERENCES accounts(account_id),
    txn_date    DATE NOT NULL,
    amount      REAL NOT NULL,          -- always positive; see direction
    direction   TEXT NOT NULL,          -- debit | credit
    source_type TEXT NOT NULL,          -- invoice | payment | bill | bill_payment | expense
    source_id   INTEGER NOT NULL,       -- id in the table named by source_type
    memo        TEXT
);

CREATE INDEX idx_invoices_customer ON invoices(customer_id);
CREATE INDEX idx_invoices_issue_date ON invoices(issue_date);
CREATE INDEX idx_items_invoice ON invoice_items(invoice_id);
CREATE INDEX idx_payments_invoice ON payments(invoice_id);
CREATE INDEX idx_bills_vendor ON bills(vendor_id);
CREATE INDEX idx_expenses_dept ON expenses(department_id);
CREATE INDEX idx_expenses_date ON expenses(expense_date);
CREATE INDEX idx_txn_account ON transactions(account_id);
CREATE INDEX idx_txn_date ON transactions(txn_date);
