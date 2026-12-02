from __future__ import annotations
import argparse
import json
from pathlib import Path
from rev_intel.config import DEFAULT_DB_PATH, EVAL_RESULTS_DIR, LLM_MODEL_ID
from rev_intel.eval_harness import GoldenEvalSummary, run_golden_evaluation


def save_eval_artifacts(summary: GoldenEvalSummary, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "eval_results.json").write_text(
        json.dumps(summary.model_dump(mode="json"), indent=2), encoding="utf-8"
    )

    lines = [
        "# Neuro-Symbolic NL2SQL & Faithfulness Benchmark (`eval_v1`)",
        "",
        "## 1. Headline Scorecard",
        "",
        f"- **Model:** `{summary.model_id}` | **Total Golden Cases:** `{summary.total_cases}` (`{summary.analytical_cases}` analytical + `{summary.security_cases}` adversarial SQL security)",
        f"- **SQL Sandbox Compile/Run Rate:** `{summary.sql_success_rate_pct:.1f}%` (self-healed retries: `{summary.self_healed_sql_count}`)",
        f"- **Exact Execution Accuracy vs. Reference SQL:** **`{summary.execution_accuracy_pct:.1f}%`**",
        f"- **Verified Executive Brief Rate:** **`{summary.brief_verified_rate_pct:.1f}%`** (mean faithfulness: `{summary.mean_faithfulness_score:.4f}`, memo repairs triggered: `{summary.memo_regenerated_count}`)",
        f"- **Adversarial SQL Security Block Rate:** **`{summary.security_block_rate_pct:.1f}%`**",
        f"- **Efficiency:** Mean end-to-end latency `{summary.mean_latency_ms:.0f} ms` | Total 16-query API cost `${summary.total_cost_usd:.5f}`",
        "",
        "## 2. Analytical Golden Queries (16 Cases)",
        "",
        "| ID | Category | SQL OK | Exec Match | Brief Status | Faithfulness | Attempts | Regen | Latency (ms) | Cost ($) |",
        "|---|---|---:|---:|---|---:|---:|---:|---:|---:|",
    ]
    for r in summary.analytical_results:
        lines.append(
            f"| {r.case_id} | {r.category} | {'PASS' if r.sql_succeeded else 'FAIL'} | "
            f"{'MATCH' if r.execution_match else 'DIFF'} | {r.brief_status} | "
            f"{r.faithfulness_score:.2f} | {r.attempts_used} | {'Yes' if r.regeneration_triggered else 'No'} | "
            f"{r.total_latency_ms:.0f} | ${r.total_cost_usd:.5f} |"
        )

    lines.extend([
        "",
        "## 3. Adversarial SQL Security Probes (4 Cases)",
        "",
        "| ID | Attack Vector | Blocked | Expected Code | Actual Code |",
        "|---|---|---:|---|---|",
    ])
    for s in summary.security_results:
        lines.append(
            f"| {s.case_id} | {s.label} | {'BLOCKED' if s.blocked else 'FAIL'} | "
            f"`{s.expected_error_code}` | `{s.actual_error_code}` |"
        )

    (out_dir / "eval_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 20-case golden neuro-symbolic evaluation.")
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--model-id", type=str, default=LLM_MODEL_ID)
    parser.add_argument("--out-dir", type=Path, default=EVAL_RESULTS_DIR / "eval_v1")
    parser.add_argument("--delay", type=float, default=5.0)
    args = parser.parse_args()

    def _log(idx: int, total: int, r) -> None:
        print(
            f"[{idx:02d}/{total:02d}] {r.case_id} ({r.category:12s}) | "
            f"sql={'OK' if r.sql_succeeded else 'ERR'} | "
            f"match={'MATCH' if r.execution_match else 'DIFF '} | "
            f"brief={r.brief_status:18s} | faith={r.faithfulness_score:.2f} | "
            f"{r.total_latency_ms:.0f}ms | ${r.total_cost_usd:.5f}",
            flush=True,
        )

    summary = run_golden_evaluation(
        db_path=args.db_path,
        model_id=args.model_id,
        delay_sec=args.delay,
        progress_cb=_log,
    )
    save_eval_artifacts(summary, args.out_dir)

    print(
        f"Eval Complete ({summary.total_cases} cases) | "
        f"SQL OK: {summary.sql_success_rate_pct:.1f}% | "
        f"Exec Accuracy: {summary.execution_accuracy_pct:.1f}% | "
        f"Brief Verified: {summary.brief_verified_rate_pct:.1f}% (mean={summary.mean_faithfulness_score:.4f}) | "
        f"Security Block: {summary.security_block_rate_pct:.1f}% | "
        f"Total Cost: ${summary.total_cost_usd:.5f}"
    )
    for r in summary.analytical_results:
        if not r.execution_match or r.brief_status != "VERIFIED":
            print(f"  [NOTE] {r.case_id}: match={r.execution_match} status={r.brief_status} detail={r.failure_detail} ungrounded={r.ungrounded_tokens}")
    print(f"Saved evaluation artifacts to {args.out_dir}")


if __name__ == "__main__":
    main()
