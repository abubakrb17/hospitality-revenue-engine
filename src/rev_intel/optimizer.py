from __future__ import annotations
import sqlite3
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from rev_intel.config import DEFAULT_DB_PATH, GuardrailPolicy
from rev_intel.db import get_connection
from rev_intel.guardrails import (
    PARITY_FIRST_WARN_PCT,
    ChannelGuardrailVerdict,
    YieldDecision,
    YieldViolation,
    evaluate_channel_shift_guardrails,
)
from rev_intel.leakage import analyze_portfolio_leakage

PortfolioExecutionStatus = Literal["READY_TO_EXECUTE", "HALTED_MARGIN_GUARDRAILS"]


class DirectShiftScenario(BaseModel):
    """Parameters defining a counterfactual OTA-to-Direct shift and parity-recovery policy."""

    model_config = ConfigDict(extra="forbid")

    shift_share: float = Field(default=0.25, gt=0.0, le=1.0)
    direct_promo_discount_rate: float = Field(default=0.08, ge=0.0, le=0.50)
    direct_marketing_cost_rate: float = Field(default=0.02, ge=0.0, le=0.25)
    cannibalization_rate: float = Field(default=0.10, ge=0.0, le=1.0)
    parity_recovery_share: float = Field(default=0.50, ge=0.0, le=1.0)


class ChannelShiftSimulation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel_id: str
    channel_name: str
    ota_confirmed_gross_usd: float = Field(ge=0.0)
    shifted_gross_usd: float = Field(ge=0.0)
    displaced_ota_net_usd: float = Field(ge=0.0)
    new_direct_net_usd: float = Field(ge=0.0)
    raw_shift_profit_usd: float
    approved_shift_profit_usd: float = Field(ge=0.0)
    verdict: ChannelGuardrailVerdict


class PropertyYieldPlan(BaseModel):
    """Fail-closed direct-shift and parity-recovery simulation for a single property."""

    model_config = ConfigDict(extra="forbid")

    property_id: str
    property_name: str
    city: str
    tier: str
    available_room_nights: int = Field(ge=0)
    existing_direct_web_gross_usd: float = Field(ge=0.0)
    decision: YieldDecision
    launch_approved: bool
    approved_channels_count: int = Field(ge=0)
    blocked_channels_count: int = Field(ge=0)
    raw_channel_shift_lift_usd: float
    cannibalization_loss_usd: float = Field(ge=0.0)
    unconstrained_shift_profit_usd: float
    approved_shift_profit_usd: float = Field(ge=0.0)
    parity_enforcement_net_recovery_usd: float = Field(ge=0.0)
    total_approved_net_gain_usd: float = Field(ge=0.0)
    net_revpar_lift_usd: float = Field(ge=0.0)
    hard_blocks: list[YieldViolation]
    soft_warnings: list[YieldViolation]
    channel_simulations: list[ChannelShiftSimulation]


class PortfolioYieldPlan(BaseModel):
    """Portfolio-wide counterfactual recovery plan with strict fail-closed margin gates."""

    model_config = ConfigDict(extra="forbid")

    scenario: DirectShiftScenario
    portfolio_status: PortfolioExecutionStatus
    approved_properties_count: int = Field(ge=0)
    rejected_properties_count: int = Field(ge=0)
    total_approved_shift_profit_usd: float = Field(ge=0.0)
    total_cannibalization_loss_usd: float = Field(ge=0.0)
    total_parity_enforcement_recovery_usd: float = Field(ge=0.0)
    total_approved_net_gain_usd: float = Field(ge=0.0)
    portfolio_net_revpar_lift_usd: float = Field(ge=0.0)
    property_plans: list[PropertyYieldPlan]


def simulate_direct_shift_portfolio(
    conn: sqlite3.Connection,
    scenario: DirectShiftScenario | None = None,
    policy: GuardrailPolicy | None = None,
    property_ids: list[str] | None = None,
) -> PortfolioYieldPlan:
    """Run counterfactual OTA-to-Direct shift simulation with deterministic fail-closed guardrails."""
    scen = scenario or DirectShiftScenario()
    pol = policy or GuardrailPolicy()
    leak_report = analyze_portfolio_leakage(conn)
    direct_fee = leak_report.direct_web_fee_rate
    leak_by_prop = {p.property_id: p for p in leak_report.property_breakdowns}

    # Fetch property inventory & direct_web confirmed gross base
    prop_rows = conn.execute(
        """
        WITH inv AS (
            SELECT property_id, SUM(available_rooms) AS available_room_nights
            FROM daily_inventory
            GROUP BY property_id
        ),
        dir_web AS (
            SELECT
                property_id,
                COALESCE(SUM(CASE WHEN status = 'confirmed' AND channel_id = 'direct_web' THEN gross_revenue_usd ELSE 0.0 END), 0.0) AS direct_web_gross
            FROM bookings
            GROUP BY property_id
        )
        SELECT
            p.property_id,
            p.name AS property_name,
            p.city,
            p.tier,
            COALESCE(inv.available_room_nights, 0) AS available_room_nights,
            COALESCE(dw.direct_web_gross, 0.0) AS direct_web_gross
        FROM properties p
        LEFT JOIN inv ON p.property_id = inv.property_id
        LEFT JOIN dir_web dw ON p.property_id = dw.property_id
        ORDER BY p.property_id ASC
        """
    ).fetchall()

    # Fetch confirmed OTA revenue by property x channel
    ota_rows = conn.execute(
        """
        SELECT
            b.property_id,
            c.channel_id,
            c.channel_name,
            c.commission_rate,
            c.payment_fee_rate,
            COALESCE(SUM(b.gross_revenue_usd), 0.0) AS gross_usd,
            COALESCE(SUM(b.net_revenue_usd), 0.0) AS net_usd
        FROM bookings b
        JOIN channels c ON b.channel_id = c.channel_id
        WHERE b.status = 'confirmed' AND c.channel_type = 'ota'
        GROUP BY b.property_id, c.channel_id, c.channel_name, c.commission_rate, c.payment_fee_rate
        ORDER BY b.property_id ASC, gross_usd DESC
        """
    ).fetchall()

    ota_by_prop: dict[str, list[sqlite3.Row]] = {}
    for r in ota_rows:
        ota_by_prop.setdefault(r["property_id"], []).append(r)

    filter_set = set(property_ids) if property_ids else None
    denom_direct = 1.0 - direct_fee - scen.direct_marketing_cost_rate
    plans: list[PropertyYieldPlan] = []

    for pr in prop_rows:
        pid = pr["property_id"]
        if filter_set is not None and pid not in filter_set:
            continue

        avail_rn = int(pr["available_room_nights"])
        direct_web_gross = float(pr["direct_web_gross"])
        prop_leak = leak_by_prop.get(pid)
        prop_otas = ota_by_prop.get(pid, [])

        chan_sims: list[ChannelShiftSimulation] = []
        approved_chan_lift = 0.0
        total_ota_gross = 0.0
        total_ota_net = 0.0
        approved_n = 0
        blocked_n = 0

        for cr in prop_otas:
            gross = float(cr["gross_usd"])
            net = float(cr["net_usd"])
            total_ota_gross += gross
            total_ota_net += net
            take_rate = float(cr["commission_rate"]) + float(cr["payment_fee_rate"])

            verdict = evaluate_channel_shift_guardrails(
                channel_id=cr["channel_id"],
                channel_name=cr["channel_name"],
                ota_take_rate=take_rate,
                direct_fee_rate=direct_fee,
                direct_marketing_cost_rate=scen.direct_marketing_cost_rate,
                proposed_discount_rate=scen.direct_promo_discount_rate,
                shift_share=scen.shift_share,
                policy=pol,
            )

            shifted_gross = gross * scen.shift_share
            displaced_ota_net = net * scen.shift_share
            new_direct_net = max(0.0, shifted_gross * (1.0 - scen.direct_promo_discount_rate) * denom_direct)
            raw_lift = new_direct_net - displaced_ota_net

            if verdict.approved and raw_lift > 0.0:
                approved_n += 1
                approved_lift = raw_lift
                approved_chan_lift += approved_lift
            else:
                blocked_n += 1
                approved_lift = 0.0

            chan_sims.append(
                ChannelShiftSimulation(
                    channel_id=cr["channel_id"],
                    channel_name=cr["channel_name"],
                    ota_confirmed_gross_usd=round(gross, 2),
                    shifted_gross_usd=round(shifted_gross, 2),
                    displaced_ota_net_usd=round(displaced_ota_net, 2),
                    new_direct_net_usd=round(new_direct_net, 2),
                    raw_shift_profit_usd=round(raw_lift, 2),
                    approved_shift_profit_usd=round(approved_lift, 2),
                    verdict=verdict,
                )
            )

        prop_hard_blocks: list[YieldViolation] = []
        prop_soft_warnings: list[YieldViolation] = []

        if approved_n == 0:
            prop_hard_blocks.append(
                YieldViolation(
                    code="ALL_CHANNELS_BLOCKED",
                    severity="HARD_BLOCK",
                    message="Zero OTA channels passed unit-economics margin guardrails; promo halted.",
                )
            )
            cannibalization_loss = 0.0
            unconstrained_shift = 0.0
            approved_shift_profit = 0.0
        else:
            # Existing Direct Website guests claiming a non-fenced direct promo reduce net yield
            cannibalization_loss = (
                direct_web_gross
                * scen.cannibalization_rate
                * scen.direct_promo_discount_rate
                * (1.0 - direct_fee)
            )
            unconstrained_shift = approved_chan_lift - cannibalization_loss
            if unconstrained_shift <= 0.0:
                prop_hard_blocks.append(
                    YieldViolation(
                        code="CANNIBALIZATION_WIPES_OUT_LIFT",
                        severity="HARD_BLOCK",
                        message=(
                            f"Direct cannibalization (${cannibalization_loss:,.2f}) exceeds channel shift "
                            f"savings (${approved_chan_lift:,.2f}); promo rejected for this property."
                        ),
                    )
                )
                approved_shift_profit = 0.0
            else:
                approved_shift_profit = unconstrained_shift

        # Parity enforcement net recovery on remaining non-shifted OTA volume (zero double-counting)
        weighted_ota_keep = (total_ota_net / total_ota_gross) if total_ota_gross > 0.0 else 0.80
        eff_shift_fraction = scen.shift_share if (not prop_hard_blocks and approved_n > 0) else 0.0
        parity_erosion = prop_leak.confirmed_parity_erosion_usd if prop_leak else 0.0
        parity_net_recovery = (
            parity_erosion * (1.0 - eff_shift_fraction) * scen.parity_recovery_share * weighted_ota_keep
        )

        if not prop_hard_blocks:
            if prop_leak and prop_leak.parity_violation_rate_pct >= PARITY_FIRST_WARN_PCT:
                prop_soft_warnings.append(
                    YieldViolation(
                        code="FIX_PARITY_BEFORE_PROMO",
                        severity="SOFT_WARN",
                        message=(
                            f"Parity violation rate is {prop_leak.parity_violation_rate_pct:.1f}% "
                            f"(>= {PARITY_FIRST_WARN_PCT:.0f}%); tighten OTA parity alongside direct promos."
                        ),
                    )
                )
            for cs in chan_sims:
                for sw in cs.verdict.soft_warnings:
                    if not any(existing.code == sw.code for existing in prop_soft_warnings):
                        prop_soft_warnings.append(sw)

        if prop_hard_blocks:
            prop_decision: YieldDecision = "REJECTED"
            launch_ok = False
        elif prop_soft_warnings:
            prop_decision = "APPROVED_WITH_WARNINGS"
            launch_ok = True
        else:
            prop_decision = "APPROVED"
            launch_ok = True

        total_approved_gain = approved_shift_profit + parity_net_recovery
        revpar_lift = (total_approved_gain / avail_rn) if avail_rn > 0 else 0.0

        plans.append(
            PropertyYieldPlan(
                property_id=pid,
                property_name=pr["property_name"],
                city=pr["city"],
                tier=pr["tier"],
                available_room_nights=avail_rn,
                existing_direct_web_gross_usd=round(direct_web_gross, 2),
                decision=prop_decision,
                launch_approved=launch_ok,
                approved_channels_count=approved_n,
                blocked_channels_count=blocked_n,
                raw_channel_shift_lift_usd=round(approved_chan_lift, 2),
                cannibalization_loss_usd=round(cannibalization_loss, 2),
                unconstrained_shift_profit_usd=round(unconstrained_shift, 2),
                approved_shift_profit_usd=round(approved_shift_profit, 2),
                parity_enforcement_net_recovery_usd=round(parity_net_recovery, 2),
                total_approved_net_gain_usd=round(total_approved_gain, 2),
                net_revpar_lift_usd=round(revpar_lift, 2),
                hard_blocks=prop_hard_blocks,
                soft_warnings=prop_soft_warnings,
                channel_simulations=chan_sims,
            )
        )

    plans.sort(key=lambda p: (-p.approved_shift_profit_usd, -p.total_approved_net_gain_usd, p.property_id))

    approved_props = sum(1 for p in plans if p.launch_approved)
    rejected_props = len(plans) - approved_props
    total_avail_rn = sum(p.available_room_nights for p in plans)
    tot_shift = round(sum(p.approved_shift_profit_usd for p in plans), 2)
    tot_cannib = round(sum(p.cannibalization_loss_usd for p in plans if p.launch_approved), 2)
    tot_parity = round(sum(p.parity_enforcement_net_recovery_usd for p in plans), 2)
    tot_gain = round(sum(p.total_approved_net_gain_usd for p in plans), 2)
    port_revpar_lift = round(tot_gain / total_avail_rn, 2) if total_avail_rn > 0 else 0.0

    status: PortfolioExecutionStatus = (
        "READY_TO_EXECUTE" if approved_props > 0 else "HALTED_MARGIN_GUARDRAILS"
    )

    return PortfolioYieldPlan(
        scenario=scen,
        portfolio_status=status,
        approved_properties_count=approved_props,
        rejected_properties_count=rejected_props,
        total_approved_shift_profit_usd=tot_shift,
        total_cannibalization_loss_usd=tot_cannib,
        total_parity_enforcement_recovery_usd=tot_parity,
        total_approved_net_gain_usd=tot_gain,
        portfolio_net_revpar_lift_usd=port_revpar_lift,
        property_plans=plans,
    )


def run_yield_simulation(
    scenario: DirectShiftScenario | None = None,
    db_path: Path = DEFAULT_DB_PATH,
    policy: GuardrailPolicy | None = None,
    property_ids: list[str] | None = None,
) -> PortfolioYieldPlan:
    with get_connection(db_path, read_only=True) as conn:
        return simulate_direct_shift_portfolio(
            conn=conn,
            scenario=scenario,
            policy=policy,
            property_ids=property_ids,
        )
