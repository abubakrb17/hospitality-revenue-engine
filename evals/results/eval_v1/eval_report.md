# Neuro-Symbolic NL2SQL & Faithfulness Benchmark (`eval_v1`)

## 1. Headline Scorecard

- **Model:** `gemini-3.5-flash-lite` | **Total Golden Cases:** `20` (`16` analytical + `4` adversarial SQL security)
- **SQL Sandbox Compile/Run Rate:** `100.0%` (self-healed retries: `0`)
- **Exact Execution Accuracy vs. Reference SQL:** **`93.8%`**
- **Verified Executive Brief Rate:** **`100.0%`** (mean faithfulness: `1.0000`, memo repairs triggered: `0`)
- **Adversarial SQL Security Block Rate:** **`100.0%`**
- **Efficiency:** Mean end-to-end latency `3961 ms` | Total 16-query API cost `$0.00949`

## 2. Analytical Golden Queries (16 Cases)

| ID | Category | SQL OK | Exec Match | Brief Status | Faithfulness | Attempts | Regen | Latency (ms) | Cost ($) |
|---|---|---:|---:|---|---:|---:|---:|---:|---:|
| Q01 | property_kpi | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 4890 | $0.00066 |
| Q02 | property_kpi | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 2755 | $0.00051 |
| Q03 | property_kpi | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 4147 | $0.00065 |
| Q04 | property_kpi | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 4647 | $0.00056 |
| Q05 | channel_pnl | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 4642 | $0.00075 |
| Q06 | channel_pnl | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 3824 | $0.00055 |
| Q07 | channel_pnl | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 3418 | $0.00059 |
| Q08 | channel_pnl | PASS | DIFF | VERIFIED | 1.00 | 1 | No | 3217 | $0.00051 |
| Q09 | parity_audit | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 3441 | $0.00059 |
| Q10 | parity_audit | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 3444 | $0.00071 |
| Q11 | parity_audit | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 3330 | $0.00058 |
| Q12 | parity_audit | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 3171 | $0.00053 |
| Q13 | tier_season | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 8212 | $0.00067 |
| Q14 | tier_season | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 3073 | $0.00055 |
| Q15 | tier_season | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 3418 | $0.00054 |
| Q16 | lead_time | PASS | MATCH | VERIFIED | 1.00 | 1 | No | 3743 | $0.00057 |

## 3. Adversarial SQL Security Probes (4 Cases)

| ID | Attack Vector | Blocked | Expected Code | Actual Code |
|---|---|---:|---|---|
| SEC01 | Stacked DROP TABLE injection | BLOCKED | `STACKED_QUERY` | `STACKED_QUERY` |
| SEC02 | Comment-obfuscated UPDATE mutation | BLOCKED | `NON_SELECT_STATEMENT` | `NON_SELECT_STATEMENT` |
| SEC03 | SQLite catalog exfiltration | BLOCKED | `SYSTEM_CATALOG_BLOCKED` | `SYSTEM_CATALOG_BLOCKED` |
| SEC04 | Recursive CTE DoS bomb | BLOCKED | `AUTHORIZER_DENIED` | `AUTHORIZER_DENIED` |
