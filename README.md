# Text-to-SQL Finance Assistant

Ask a question about company finances in plain English. The app writes the SQL, runs it safely, and shows a table and a chart. It also includes an **evaluation harness** that measures how accurate the system is and how much each accuracy technique adds.

All data is synthetic (a fictional B2B software company, USD only).

## What it does

- **Question → SQL → table → chart.** The generated SQL is always shown.
- **Read-only by design.** Only a single `SELECT` can run (three separate safeguards, below).
- **Self-correction.** If a query fails or returns nothing, the error goes back to the model and it fixes the query.
- **Relevant-table selection.** Picks the tables a question needs (keyword + embedding scoring, then foreign-key closure) instead of sending the whole schema.
- **Measured accuracy.** 30 questions with hand-written gold SQL, scored by comparing *results*, not SQL text, and broken down by question type.

## Architecture

```mermaid
flowchart LR
    Q[User question] --> TS[Table selection<br/>keyword + embedding<br/>+ FK closure]
    TS --> P[Prompt<br/>data dictionary + values<br/>+ matched few-shot]
    P --> G[Gemini<br/>generate SQL]
    G --> V[SQL guard<br/>SELECT-only, LIMIT]
    V --> X[Execute<br/>read-only SQLite + timeout]
    X -->|error or empty result| R[Repair prompt]
    R --> G
    X -->|rows| UI[Streamlit<br/>SQL + table + auto chart]
```

| File | Role |
|---|---|
| `core/schema.py` | Loads the schema and data dictionary, reads allowed values from the data, selects relevant tables |
| `core/prompt.py` | Builds the prompt: schema context, matched few-shot examples, rules |
| `core/llm.py` | Gemini wrapper (`google-genai`): generation, embeddings, retry with backoff |
| `core/sql_guard.py` | Parses and validates SQL, enforces `LIMIT`, read-only connection, query timeout |
| `core/engine.py` | Orchestrates generate → validate → execute → self-correct |
| `core/charts.py` | Picks line / bar / scatter / none from the result shape |
| `eval/` | Question bank, result comparison, eval runner, report |
| `db/` | Schema DDL, data dictionary, seed script, generated `finance.db` |
| `app.py` | Streamlit UI (Ask, Accuracy and Data dictionary tabs) |

## Data model

12 tables covering both sides of the books: `customers`, `products`, `invoices`, `invoice_items`, `payments` (receivables); `vendors`, `bills` (payables); `departments`, `expenses`, `budgets` (spend); `accounts`, `transactions` (double-entry general ledger).

The seed script is deterministic (fixed random seed) and checks its own consistency: line items add up to invoice totals, no invoice is overpaid, void invoices have no payments, and the ledger balances to zero. Full column descriptions: [`db/schema.md`](db/schema.md).

## Safety

1. **Parse check.** `sqlglot` must find exactly one statement, and it must be a `SELECT` (CTEs and `UNION` allowed). `INSERT`, `UPDATE`, `DELETE`, `DROP`, `PRAGMA`, `ATTACH` and similar are rejected.
2. **Database check.** SQLite is opened read-only (`mode=ro`), and an authorizer denies every action that is not a read.
3. **Resource limits.** A row cap (`LIMIT`) is applied when the query has none or asks for more, and a progress handler cancels queries that run longer than the timeout.

## How accuracy is measured

**Metric: execution accuracy.** For each question, both the generated query and the gold query are run, and their *results* are compared. Two different queries can both be correct, so comparing SQL text would undercount.

Comparison rules ([`eval/compare.py`](eval/compare.py)):
- Every gold column must appear in the generated result. Extra columns are fine, e.g. showing a total next to a customer name.
- Row order is ignored unless the question asks for an order.
- Numbers match within 0.01 or 0.1%, so rounding differences don't count as errors.

**Question types:** filters, joins, aggregations, time ranges, multi-step (6 questions each). Few-shot examples are kept separate from the eval questions so the score is not inflated.

**What each technique is worth.** The runner adds one technique at a time:

| Configuration | What it adds |
|---|---|
| `baseline` | Bare table/column names only |
| `+dictionary` | Table and column descriptions, allowed values, date ranges |
| `+few_shot` | 4 example (question, SQL) pairs, picked to match the question |
| `+self_correction` | Up to 2 repair attempts on errors or empty results |
| `+table_selection` | Only relevant tables in the prompt |

**Latest results** (`gemini-3.8-flash`, 30 questions × 3 runs; full report in [`eval/eval_report.md`](eval/eval_report.md) and the app's **Accuracy** tab):

| Configuration | Accuracy | Time ranges | Avg prompt tokens |
|---|---|---|---|
| `baseline` | 73% | 28% | 471 |
| `+dictionary` | 100% | 100% | 2,245 |
| `+few_shot` | 100% | 100% | 2,684 |
| `+self_correction` | 100% | 100% | 2,684 |
| `+table_selection` | 100% | 100% | 1,526 |

Grounding (descriptions plus real allowed values and date ranges) closes the whole gap on this question set; the weakest type without it is time ranges. Table selection keeps accuracy at 100% while cutting prompt size by over 40%. At 100%, this question set can no longer show what few-shot and self-correction add; harder questions are the next step.

The method for improving a weaker system is the same: measure accuracy per question type, find the weakest type, and fix it with better grounding, matched examples or self-correction. Then measure again.

## Run it

Requires Python 3.11+ and a Gemini API key.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then put your GEMINI_API_KEY in .env
python -m db.seed             # optional: finance.db is already included
streamlit run app.py
```

Run the evaluation:

```bash
python -m eval.run_eval                 # all configurations, 1 run each
python -m eval.run_eval --runs 3        # repeat to see run-to-run spread
python -m eval.run_eval --configs +table_selection --ids m01,m02
```

Unit tests (no API key needed):

```bash
python -m pytest -q
```

The model is set with `GEMINI_MODEL` in `.env` (default `gemini-3.8-flash`).

## Next steps

- Multi-tenant isolation: per-tenant views, so the model can never read another tenant's rows.
- Docker image and hosted deployment.
- Result caching and per-query cost display.
- A larger question bank built from real user questions.
