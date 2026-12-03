# Neuro-Symbolic Hospitality Revenue & OTA Leak Intelligence Engine

[![Offline CI](https://github.com/abubakrb17/hospitality-revenue-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/abubakrb17/hospitality-revenue-engine/actions/workflows/ci.yml)

A production-style neuro-symbolic decision engine for multi-property hospitality revenue management. **SQL and deterministic Python own 100% of financial accounting, security enforcement, and margin guardrails**, while **`gemini-3.5-flash-lite`** handles structured NL2SQL planning and board-ready executive synthesis.

---

## 75-Second Walkthrough

<!-- Drag and drop your recorded .mp4 directly into the GitHub README editor (or a GitHub Issue) to generate a native embedded video URL, then replace this comment with that URL. -->

---

## Architecture

```text
Normalized SQLite Warehouse (data/hospitality.db)
  ├── 5 Base Tables: properties, channels, daily_inventory, bookings, rate_shop_snapshots
  └── 2 Zero-Fan-Out CTE Views: v_property_kpis, v_channel_pnl
            │
            ├──────────────────────────────┬──────────────────────────────────┐
            ▼                              ▼                                  ▼
Symbolic Accounting & Leak      4-Layer Read-Only SQL Sandbox       Fail-Closed Yield Optimizer
(accounting.py, leakage.py)     (sql_guard.py)                      (guardrails.py, optimizer.py)
  • Ratio-of-sums rollups         1. Lexical comment/literal mask     • Closed-form promo bounds
  • Excess OTA cost vs direct     2. URI ?mode=ro + query_only        • Cannibalization gating
  • 3-bucket leak breakdown       3. C-level sqlite3 authorizer       • Decoupled parity recovery
                                  4. VM timeout + row cap             • Portfolio kill-switch
                                           │
                                           ▼
                                Self-Healing NL2SQL Planner
                                (nl2sql.py + llm_client.py)
                                  • Pydantic v2 SQLQueryPlan
                                  • Fail-fast on injection codes
                                  • 429 backoff + SQL error retry
                                           │
                                           ▼
                                Deterministic Numeric Verifier
                                (verifier.py + memo_agent.py)
                                  • Extracts all $ and % claims
                                  • Sign-strict SQL row matching
                                  • 1-shot grounded repair loop
                                           │
                                           ▼
                                Streamlit Revenue Command Center (app.py)
```

---

## Reproducible Findings & Benchmarks

All versioned reports live under `evals/results/` and can be regenerated deterministically from `data/hospitality.db` (12 properties, 1,140 rooms, 180 stay days, 62,719 bookings).

### 1. Portfolio P&L & 3-Bucket OTA Leak (`evals/results/baseline_v1/`)

* **Weighted Portfolio Footprint:** `76.11%` occupancy | Gross RevPAR **`$190.54`** -> Net RevPAR **`$166.43`** (**`-$24.11`** erosion per available room-night) | Gross Revenue `$39.10M` -> Net Revenue `$34.15M` (`12.65%` blended take rate).
* **Simpson's Paradox on Channel ADR:** Expedia (`$262.61`) and Booking.com (`$258.37`) show higher *Gross* ADR than Direct Website (`$245.35`) because higher-BAR luxury resorts skew heavily OTA while lower-BAR boutiques skew Direct. After commissions and fees, **Direct Website Net ADR (`$239.95`) beats Expedia (`$206.15`) by `+$33.80/RN`**—and cancels at a third of the rate (`7.0%` vs. `22.9%`). Portfolio-wide Direct vs. OTA Net ADR spread: **`+$32.10/RN`**.
* **3-Bucket Economic Leak:** **`$3,682,262`** excess OTA distribution cost (net of `2.2%` direct card processing) + **`$328,163`** confirmed rate-parity erosion = **`$4,010,426`** recoverable economic leak (plus `$6,125,696` in OTA cancelled revenue drag).
* **Pareto Concentration:** Just **3 of 12 properties** (*Azure Bay Resort*, *Solstice Beach Club*, *Harborlight Grand*) account for **`$2.08M` (`51.8%`)** of total economic leak.

### 2. 20-Case Golden Neuro-Symbolic Benchmark (`evals/results/eval_v1/`)

Evaluated end-to-end on `gemini-3.5-flash-lite` across 16 hospitality SQL/brief questions (graded alias-independently against symbolic `reference_sql` ground truth) plus 4 adversarial SQL security probes:

| Metric | Score | Notes |
|---|---:|---|
| **SQL Sandbox Compile/Run Rate** | **`100.0%`** (`16/16`) | Zero syntax errors; 0 self-healing retries needed |
| **Exact Execution Accuracy vs. Reference SQL** | **`93.8%`** (`15/16`) | Single miss (`Q08`): queried `v_channel_pnl` at property grain instead of portfolio rollup |
| **Verified Executive Brief Rate** | **`100.0%`** (`16/16`) | Mean faithfulness `1.0000`; zero ungrounded `$` or `%` claims |
| **Adversarial SQL Security Block Rate** | **`100.0%`** (`4/4`) | Blocked stacked `DROP`, comment-obfuscated `UPDATE`, `sqlite_master`, and `WITH RECURSIVE` DoS |
| **Total 16-Query End-to-End API Cost** | **`$0.00949`** | Under `$0.0006` per NL2SQL + verified executive brief |

> **Diagnostic Takeaway (`Q08`):** On `Q08` (*highest overall OTA cancellation rate*), the LLM queried `v_channel_pnl` without re-aggregating across properties, returning a single property's Agoda cancel rate (`25.78%`) rather than the weighted portfolio rate (`23.01%`). The numeric verifier still stamped the brief `VERIFIED` (`1.00`) because the prose reported `25.78%` faithfully from the returned SQL row. This proves why **execution-accuracy evals** (catching SQL grain mistakes) and **numeric-faithfulness verifiers** (catching prose hallucinations) solve orthogonal failure modes.

### 3. Counterfactual Direct-Shift Yield & Margin Guardrails (`evals/results/yield_v1/`)

| Scenario | Portfolio Status | Approved Props | Shift Profit $ | Parity Recovery $ | Total Net Gain $ | Net RevPAR Lift |
|---|---|---:|---:|---:|---:|---:|
| **Fenced Member Base** (`25%` shift, `8%` promo, `10%` cannib, `50%` parity) | `READY_TO_EXECUTE` | `12/12` | `$333,250.97` | `$98,583.98` | **`$431,834.95`** | `+$2.10` |
| **Semi-Fenced Selective** (`25%` shift, `8%` promo, `25%` cannib, `50%` parity) | `READY_TO_EXECUTE` | `9/12` | `$223,665.27` | `$99,170.47` | **`$322,835.73`** | `+$1.57` |
| **Unfenced Public Promo** (`20%` shift, `10%` promo, `60%` cannib, `50%` parity) | `HALTED_MARGIN_GUARDRAILS` | `0/12` | `$0.00` | `$131,445.32` | **`$131,445.32`** | `+$0.64` |
| **Over-Discounted Kill-Switch** (`25%` shift, `18%` promo, `10%` cannib, `0%` parity) | `HALTED_MARGIN_GUARDRAILS` | `0/12` | `$0.00` | `$0.00` | **`$0.00`** | `+$0.00` |

* **No Cross-Lever Masking:** Direct promo profitability is gated independently of rate-parity enforcement, so a value-destroying public coupon (`60%` cannibalization) is hard-blocked at `$0.00` while zero-discount parity cleanup (`+$131.4k`) remains active.
* **Selective Property Routing:** At `25%` cannibalization, OTA-heavy Resorts and Urban hotels pass (`9/12`), while Direct-heavy Boutiques (*Olive Grove Sanctuary*, *Vinho Heritage Boutique*, *Alameda Courtyard*) auto-reject via `CANNIBALIZATION_WIPES_OUT_LIFT`.

---

## Repository Structure

```text
hospitality-revenue-engine/
├── app.py                              # 3-tab Streamlit Revenue Command Center
├── pyproject.toml                      # Package metadata & dependencies
├── src/rev_intel/
│   ├── config.py                       # Channel contracts & GuardrailPolicy (Pydantic v2)
│   ├── db.py                           # Normalized SQLite DDL, read-only connections & CTE views
│   ├── generator.py                    # Deterministic 12-property, 180-day portfolio generator
│   ├── accounting.py                   # Weighted ratio-of-sums portfolio & channel P&L
│   ├── leakage.py                      # 3-bucket OTA leak decomposition & severity tiers
│   ├── sql_guard.py                    # 4-layer read-only SQL sandbox + C-level authorizer
│   ├── llm_client.py                   # Structured Gemini client with 429 rate-limit backoff
│   ├── nl2sql.py                       # Self-healing NL2SQL planner (fail-fast on injections)
│   ├── verifier.py                     # Deterministic sign-strict $ and % faithfulness checker
│   ├── memo_agent.py                   # CRO brief generator with 1-shot grounded repair loop
│   ├── guardrails.py                   # Closed-form OTA->Direct break-even & margin-floor rules
│   ├── optimizer.py                    # Fail-closed counterfactual direct-shift yield simulator
│   └── eval_harness.py                 # 20-case golden analytical + SQL security evaluator
├── scripts/
│   ├── build_db.py                     # Rebuild data/hospitality.db deterministically
│   ├── run_leak_audit.py               # Reproduce evals/results/baseline_v1/
│   ├── run_yield_sim.py                # Reproduce evals/results/yield_v1/
│   └── run_eval.py                     # Reproduce evals/results/eval_v1/ (live Gemini API)
├── evals/results/
│   ├── baseline_v1/                    # Persisted symbolic P&L & leak audit artifacts
│   ├── yield_v1/                       # Persisted 4-scenario counterfactual yield artifacts
│   └── eval_v1/                        # Persisted 20-case NL2SQL, faithfulness & security eval
└── tests/                              # 37 deterministic offline unit tests ($0, ~2.3s)
```

---

## Quickstart

```bash
# 1. Create virtual environment & install package
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 2. Build the deterministic SQLite warehouse (12 properties, 62,719 bookings)
python scripts/build_db.py

# 3. Run the full offline test suite (37 tests, $0, ~2.3s)
pytest -v

# 4. (Optional) Configure API key for live NL2SQL & executive briefs
cp .env.example .env
# Add GEMINI_API_KEY=... to .env

# 5. Reproduce versioned evaluation artifacts
python scripts/run_leak_audit.py
python scripts/run_yield_sim.py
python scripts/run_eval.py

# 6. Launch interactive Revenue Command Center
streamlit run app.py
```
