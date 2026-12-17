# Archived: first Azure runs on the hand-written (synthetic) dataset

These are the first measured Azure results (17 Dec 2026), produced with the team-written workload
(`python3 -m experiments.build_datasets --source synthetic`: 60 validation + 120 test queries, 6 categories).
They were superseded by the runs on the Quora Question Pairs dataset (GLUE QQP), which is now the default.

Kept for transparency. Headline numbers (120 test queries, gpt-4.1-mini, Standard_E2as_v5):

| Run | Hit rate | Incorrect hits | Mean latency change | Token cost change |
|---|---|---|---|---|
| Calibrated tau* = 0.66 | 32.5% (39/120) | 0 of 39 | -20.5% [95% CI 4.6, 35.3] | -34.1% [24.8, 43.4] |
| Static tau = 0.86 (`static_tau086/`) | 16.7% (20/120) | 0 of 20 | -0.2% [-15.9, 14.0] | -17.5% [10.8, 25.4] |

Files: `calibration_report.json`, `analysis.md`, `calibration_sweep.png`, the raw JSONL records and charts,
plus the dataset itself (`seed_intents.json`, `validation_queries.json`, `test_queries.json`).
