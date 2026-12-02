from __future__ import annotations
import argparse
import json
from pathlib import Path
from rev_intel.config import DEFAULT_DB_PATH, EVAL_RESULTS_DIR
from rev_intel.optimizer import DirectShiftScenario, run_yield_simulation

DEFAULT_SCENARIOS: tuple[tuple[str, str, DirectShiftScenario], ...] = (
    (
        "fenced_member_base",
        "Fenced Member Direct-Shift (25% shift, 8% promo, 10% cannib, 50% parity)",
        DirectShiftScenario(
            shift_share=0.25,
            direct_promo_discount_rate=0.08,
            direct_marketing_cost_rate=0.02,
            cannibalization_rate=0.10,
            parity_recovery_share=0.50,
        ),
    ),
    (
        "semi_fenced_selective",
        "Semi-Fenced Direct Promo (25% shift, 8% promo, 25% cannib, 50% parity)",
        DirectShiftScenario(
            shift_share=0.25,
            direct_promo_discount_rate=0.08,
            direct_marketing_cost_rate=0.02,
            cannibalization_rate=0.25,
            parity_recovery_share=0.50,
        ),
    ),
    (
        "unfenced_public_promo",
        "Unfenced Public Promo (20% shift, 10% promo, 60% cannib, 50% parity)",
        DirectShiftScenario(
            shift_share=0.20,
            direct_promo_discount_rate=0.10,
            direct_marketing_cost_rate=0.02,
            cannibalization_rate=0.60,
            parity_recovery_share=0.50,
        ),
    ),
    (
        "over_discounted_halt",
        "Over-Discounted Kill-Switch (25% shift, 18% promo, 10% cannib, 0% parity)",
        DirectShiftScenario(
            shift_share=0.25,
            direct_promo_discount_rate=0.18,
            direct_marketing_cost_rate=0.02,
            cannibalization_rate=0.10,
            parity_recovery_share=0.00,
        ),
    ),
)


def run_yield_benchmark(
    db_path: Path = DEFAULT_DB_PATH,
    out_dir: Path = EVAL_RESULTS_DIR / "yield_v1",
) -> dict:
    results: list[dict] = []
    for key, label, scen in DEFAULT_SCENARIOS:
        plan = run_yield_simulation(scenario=scen, db_path=db_path)
        results.append({
            "scenario_id": key,
            "label": label,
            "plan": plan.model_dump(mode="json"),
        })

    payload = {
        "db_path": db_path.name,
        "scenario_count": len(results),
        "scenarios": results,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "yield_simulations.json").write_text(
        json.dumps(payload, indent=2), encoding="utf-8"
    )

    lines = [
        "# Counterfactual Direct-Shift Yield & Margin Guardrails (`yield_v1`)",
        "",
        "## 1. Scenario Comparison Matrix",
        "",
        "| Scenario | Portfolio Status | Approved Props | Shift Profit $ | Cannib Loss $ | Parity Recovery $ | Total Net Gain $ | Net RevPAR Lift |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for item in results:
        p = item["plan"]
        total_props = p["approved_properties_count"] + p["rejected_properties_count"]
        lines.append(
            f"| {item['label']} | **{p['portfolio_status']}** | "
            f"{p['approved_properties_count']}/{total_props} | "
            f"${p['total_approved_shift_profit_usd']:,.2f} | "
            f"-${p['total_cannibalization_loss_usd']:,.2f} | "
            f"${p['total_parity_enforcement_recovery_usd']:,.2f} | "
            f"**${p['total_approved_net_gain_usd']:,.2f}** | "
            f"+${p['portfolio_net_revpar_lift_usd']:.2f} |"
        )

    selective = next(x["plan"] for x in results if x["scenario_id"] == "semi_fenced_selective")
    lines.extend([
        "",
        "## 2. Selective Property Routing (`semi_fenced_selective` — 25% Cannibalization)",
        "",
        "| Property | Tier | Decision | Raw Shift $ | Cannib $ | Approved Shift $ | Parity Rec $ | Net RevPAR Lift | Flags |",
        "|---|---|---|---:|---:|---:|---:|---:|---|",
    ])
    for pr in selective["property_plans"]:
        flags = ", ".join(
            [b["code"] for b in pr["hard_blocks"]] + [w["code"] for w in pr["soft_warnings"]]
        ) or "-"
        lines.append(
            f"| {pr['property_name']} ({pr['city']}) | {pr['tier']} | **{pr['decision']}** | "
            f"${pr['raw_channel_shift_lift_usd']:,.2f} | -${pr['cannibalization_loss_usd']:,.2f} | "
            f"${pr['approved_shift_profit_usd']:,.2f} | ${pr['parity_enforcement_net_recovery_usd']:,.2f} | "
            f"+${pr['net_revpar_lift_usd']:.2f} | {flags} |"
        )

    (out_dir / "yield_simulations_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Run and persist counterfactual direct-shift yield simulations.")
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--out-dir", type=Path, default=EVAL_RESULTS_DIR / "yield_v1")
    args = parser.parse_args()
    payload = run_yield_benchmark(args.db_path, args.out_dir)
    for item in payload["scenarios"]:
        p = item["plan"]
        print(
            f"[{item['scenario_id']:22s}] {p['portfolio_status']:24s} | "
            f"approved={p['approved_properties_count']:2d}/12 | "
            f"shift=${p['total_approved_shift_profit_usd']:10,.2f} | "
            f"parity=${p['total_parity_enforcement_recovery_usd']:10,.2f} | "
            f"total=${p['total_approved_net_gain_usd']:10,.2f}"
        )
    print(f"Saved yield simulation artifacts to {args.out_dir}")


if __name__ == "__main__":
    main()
