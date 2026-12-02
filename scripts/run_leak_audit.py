from __future__ import annotations
import argparse
import json
from pathlib import Path
from rev_intel.accounting import load_accounting_snapshot
from rev_intel.config import DEFAULT_DB_PATH, EVAL_RESULTS_DIR
from rev_intel.leakage import load_leakage_report


def run_baseline_audit(
    db_path: Path = DEFAULT_DB_PATH,
    out_dir: Path = EVAL_RESULTS_DIR / "baseline_v1",
) -> dict:
    portfolio, properties, channels = load_accounting_snapshot(db_path)
    leakage = load_leakage_report(db_path)

    payload = {
        "db_path": str(db_path.name),
        "portfolio_kpi": portfolio.model_dump(mode="json"),
        "channel_pnl": [c.model_dump(mode="json") for c in channels],
        "property_kpis": [p.model_dump(mode="json") for p in properties],
        "leakage_report": leakage.model_dump(mode="json"),
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "baseline_audit.json").write_text(
        json.dumps(payload, indent=2), encoding="utf-8"
    )

    lines = [
        "# Symbolic Hospitality P&L & OTA Leak Baseline (`baseline_v1`)",
        "",
        "## 1. Weighted Portfolio Summary",
        "",
        f"- **Portfolio Footprint:** `{portfolio.property_count}` properties | `{portfolio.total_rooms:,}` rooms | `{portfolio.available_room_nights:,}` available room-nights",
        f"- **Occupancy & RevPAR:** `{portfolio.occupancy_pct:.2f}%` occupancy | Gross RevPAR `${portfolio.gross_revpar_usd:.2f}` -> Net RevPAR `${portfolio.net_revpar_usd:.2f}` (`-${portfolio.revpar_erosion_usd:.2f}` erosion)",
        f"- **Revenue & Take Rate:** Gross `${portfolio.gross_revenue_usd:,.2f}` | Net `${portfolio.net_revenue_usd:,.2f}` | Blended Take Rate `{portfolio.blended_take_rate_pct:.2f}%`",
        f"- **Direct vs. OTA Net ADR Spread:** `${portfolio.direct_vs_ota_net_adr_spread_usd:+,.2f}` / room-night",
        f"- **3-Bucket Economic Leak:** Excess OTA Distribution `${leakage.total_excess_ota_cost_usd:,.2f}` + Confirmed Parity Erosion `${leakage.total_confirmed_parity_erosion_usd:,.2f}` = **`${leakage.total_economic_leak_usd:,.2f}`** (plus `${leakage.total_ota_cancelled_drag_usd:,.2f}` OTA cancellation drag)",
        "",
        "## 2. Channel P&L Breakdown",
        "",
        "| Channel | Type | Share% | Cancel% | Gross ADR | Net ADR | Take% | Net Revenue $ |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for c in channels:
        lines.append(
            f"| {c.channel_name} | {c.channel_type} | {c.room_night_share_pct:.1f}% | "
            f"{c.cancel_rate_pct:.1f}% | ${c.gross_adr_usd:.2f} | ${c.net_adr_usd:.2f} | "
            f"{c.effective_take_rate_pct:.1f}% | ${c.net_revenue_usd:,.2f} |"
        )

    lines.extend([
        "",
        "## 3. Property OTA Leak Decomposition",
        "",
        "| Property | Severity | OTA Share% | Excess OTA $ | Parity Erosion $ | Total Leak $ | Parity Viol% | Worst OTA |",
        "|---|---|---:|---:|---:|---:|---:|---|",
    ])
    for p in leakage.property_breakdowns:
        lines.append(
            f"| {p.property_name} ({p.city}) | **{p.severity}** | {p.ota_share_pct:.1f}% | "
            f"${p.excess_ota_distribution_cost_usd:,.2f} | ${p.confirmed_parity_erosion_usd:,.2f} | "
            f"${p.total_economic_leak_usd:,.2f} | {p.parity_violation_rate_pct:.1f}% | {p.worst_parity_channel} |"
        )

    (out_dir / "baseline_audit_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Persist deterministic hospitality baseline P&L and leak audit.")
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--out-dir", type=Path, default=EVAL_RESULTS_DIR / "baseline_v1")
    args = parser.parse_args()
    run_baseline_audit(args.db_path, args.out_dir)
    print(f"Saved baseline audit artifacts to {args.out_dir}")


if __name__ == "__main__":
    main()
