# Eval report

- Model: `gemini-3.8-flash`
- Questions: 30 · runs per config: 3
- Generated: 2026-12-21 15:30 (`+table_selection` re-run 2026-12-22 19:06)

Metric: **execution accuracy**. The generated query and the hand-written gold query are both run, and their results are compared (row order ignored unless the question asks for one; extra columns allowed; numbers within 0.01 or 0.1%).

## Each technique added in turn

| Configuration | Accuracy | filters | joins | aggregations | time_ranges | multi_step | Avg attempts | Avg latency (s) | Avg tokens in |
|---|---|---|---|---|---|---|---|---|---|
| baseline | 73% ± 0% | 78% | 83% | 100% | 28% | 78% | 1.00 | 4.4 | 471 |
| +dictionary | 100% ± 0% | 100% | 100% | 100% | 100% | 100% | 1.00 | 3.8 | 2,245 |
| +few_shot | 100% ± 0% | 100% | 100% | 100% | 100% | 100% | 1.00 | 4.5 | 2,684 |
| +self_correction | 100% ± 0% | 100% | 100% | 100% | 100% | 100% | 1.00 | 7.1 | 2,684 |
| +table_selection | 100% ± 0% | 100% | 100% | 100% | 100% | 100% | 1.00 | 3.7 | 1,526 |

## Failures in `+table_selection` (0)
