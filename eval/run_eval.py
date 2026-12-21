"""Run the question bank through the pipeline and score execution accuracy.

Each configuration adds one technique on top of the previous one, so the report
shows what each technique is worth:

    baseline -> +dictionary -> +few_shot -> +self_correction -> +table_selection

Usage:
    python -m eval.run_eval                      # all configs, 1 run
    python -m eval.run_eval --runs 3             # repeat to measure run-to-run spread
    python -m eval.run_eval --configs +table_selection --ids m01,m02
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import yaml

from core.engine import PRESETS, Engine
from eval.compare import results_match

EVAL_DIR = Path(__file__).resolve().parent
RESULTS_DIR = EVAL_DIR / "results"
CATEGORIES = ["filters", "joins", "aggregations", "time_ranges", "multi_step"]


def load_questions(ids: set[str] | None = None) -> list[dict]:
    qs = yaml.safe_load((EVAL_DIR / "questions.yaml").read_text())
    return [q for q in qs if not ids or q["id"] in ids]


def evaluate_one(engine: Engine, q: dict, gold_rows: list[tuple], config: str, run: int) -> dict:
    try:
        res = engine.run(q["question"], PRESETS[config])
    except Exception as e:  # noqa: BLE001 - an API failure counts as a miss, but is recorded
        return {"config": config, "run": run, "id": q["id"], "category": q["category"], "question": q["question"],
                "passed": False, "reason": f"Pipeline error: {type(e).__name__}: {e}", "sql": None,
                "attempts": 0, "latency_s": 0.0, "tokens_in": 0, "tokens_out": 0}
    if res.error:
        passed, reason = False, f"Execution failed: {res.error}"
    else:
        passed, reason = results_match(gold_rows, res.rows, ordered=q.get("ordered", False))
    n_in, n_out = res.tokens
    return {"config": config, "run": run, "id": q["id"], "category": q["category"], "question": q["question"],
            "passed": passed, "reason": reason, "sql": res.sql, "attempts": len(res.attempts),
            "latency_s": round(res.latency_s, 2), "tokens_in": n_in, "tokens_out": n_out,
            "tables": res.selection.tables if res.selection else None}


def summarise(config: str, rows: list[dict], runs: int) -> dict:
    per_run = [statistics.mean(r["passed"] for r in rows if r["run"] == k) for k in range(runs)]
    by_cat = defaultdict(list)
    for r in rows:
        by_cat[r["category"]].append(r["passed"])
    return {
        "name": config,
        "options": asdict(PRESETS[config]),
        "accuracy": round(statistics.mean(per_run), 4),
        "accuracy_std": round(statistics.pstdev(per_run), 4) if runs > 1 else 0.0,
        "by_category": {c: round(statistics.mean(by_cat[c]), 4) for c in CATEGORIES if by_cat[c]},
        "avg_attempts": round(statistics.mean(r["attempts"] for r in rows), 2),
        "avg_latency_s": round(statistics.mean(r["latency_s"] for r in rows), 2),
        "avg_tokens_in": round(statistics.mean(r["tokens_in"] for r in rows)),
        "avg_tokens_out": round(statistics.mean(r["tokens_out"] for r in rows)),
    }


def write_markdown(report: dict, path: Path) -> None:
    cfgs = report["configs"]
    lines = [
        "# Eval report", "",
        f"- Model: `{report['model']}`",
        f"- Questions: {report['n_questions']} · runs per config: {report['runs']}",
        f"- Generated: {report['generated_at']}", "",
        "Metric: **execution accuracy**. The generated query and the hand-written gold query are both run, and "
        "their results are compared (row order ignored unless the question asks for one; extra columns allowed; "
        "numbers within 0.01 or 0.1%).", "",
        "## Each technique added in turn", "",
        "| Configuration | Accuracy | " + " | ".join(CATEGORIES) + " | Avg attempts | Avg latency (s) | Avg tokens in |",
        "|---|---|" + "---|" * len(CATEGORIES) + "---|---|---|",
    ]
    for c in cfgs:
        acc = f"{c['accuracy']:.0%}" + (f" ± {c['accuracy_std']:.0%}" if report["runs"] > 1 else "")
        cats = " | ".join(f"{c['by_category'].get(k, 0):.0%}" for k in CATEGORIES)
        lines.append(f"| {c['name']} | {acc} | {cats} | {c['avg_attempts']:.2f} | {c['avg_latency_s']:.1f} | {c['avg_tokens_in']:,} |")
    final = cfgs[-1]["name"]
    fails = [r for r in report["results"] if r["config"] == final and not r["passed"]]
    lines += ["", f"## Failures in `{final}` ({len(fails)})", ""]
    for r in fails:
        lines += [f"**{r['id']}** ({r['category']}, run {r['run'] + 1}): {r['question']}  ", f"{r['reason']}", "",
                  "```sql", r["sql"] or "-- no SQL", "```", ""]
    path.write_text("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--configs", default=",".join(PRESETS), help="Comma-separated preset names.")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--ids", default="", help="Only these question ids, e.g. f01,m02")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    unknown = [c for c in configs if c not in PRESETS]
    if unknown:
        raise SystemExit(f"Unknown config(s): {unknown}. Choose from {list(PRESETS)}")

    engine = Engine()
    if not engine.llm.available:
        raise SystemExit("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")
    questions = load_questions(set(filter(None, args.ids.split(","))) or None)
    gold = {q["id"]: engine.execute(q["gold_sql"].strip().rstrip(";"))[1] for q in questions}

    all_rows, summaries = [], []
    for config in configs:
        jobs = [(q, run) for run in range(args.runs) for q in questions]
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            rows = list(pool.map(lambda j: evaluate_one(engine, j[0], gold[j[0]["id"]], config, j[1]), jobs))
        s = summarise(config, rows, args.runs)
        summaries.append(s)
        all_rows += rows
        cats = "  ".join(f"{k}={v:.0%}" for k, v in s["by_category"].items())
        print(f"{config:<18} accuracy={s['accuracy']:.0%}  {cats}  latency={s['avg_latency_s']:.1f}s")

    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "model": engine.settings.gemini_model,
        "n_questions": len(questions),
        "runs": args.runs,
        "configs": summaries,
        "results": all_rows,
    }
    RESULTS_DIR.mkdir(exist_ok=True)
    (RESULTS_DIR / "latest.json").write_text(json.dumps(report, indent=2, default=str))
    with open(RESULTS_DIR / "latest.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=[k for k in all_rows[0] if k != "tables"], extrasaction="ignore")
        w.writeheader()
        w.writerows(all_rows)
    write_markdown(report, EVAL_DIR / "eval_report.md")
    print(f"\nWrote eval/eval_report.md and eval/results/latest.{{json,csv}}")


if __name__ == "__main__":
    main()
