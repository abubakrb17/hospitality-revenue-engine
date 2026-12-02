from __future__ import annotations
from pathlib import Path
import pytest
from pydantic import ValidationError
from rev_intel.config import GuardrailPolicy
from rev_intel.db import get_connection, init_schema
from rev_intel.guardrails import (
    compute_discount_bounds,
    evaluate_channel_shift_guardrails,
)
from rev_intel.optimizer import DirectShiftScenario, run_yield_simulation


def _build_yield_micro_fixture(db_path: Path) -> Path:
    """Hand-calculable 2-property DB: P1 (OTA-heavy + parity leak) vs P2 (Direct-heavy, clean)."""
    conn = get_connection(db_path, read_only=False)
    init_schema(conn)

    conn.executemany(
        "INSERT INTO properties VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("P1", "OTA Heavy Resort", "Limassol", "Resort", 10, 4.7),
            ("P2", "Direct Heavy Boutique", "Kyrenia", "Boutique", 10, 4.8),
        ],
    )
    conn.executemany(
        "INSERT INTO daily_inventory VALUES (?, ?, ?, ?, ?)",
        [
            ("P1", "2026-06-01", 10, 200.0, "Peak"),
            ("P2", "2026-06-01", 10, 200.0, "Peak"),
        ],
    )
    conn.executemany(
        "INSERT INTO bookings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("B1", "P1", "expedia", "2026-05-01", "2026-06-01", 1, 5, 5, 200.0, 1000.0, 200.0, 15.0, 785.0, "confirmed", 31),
            ("B2", "P1", "direct_web", "2026-05-15", "2026-06-01", 1, 1, 1, 200.0, 200.0, 0.0, 4.40, 195.60, "confirmed", 17),
            ("B3", "P2", "booking_com", "2026-05-10", "2026-06-01", 1, 1, 1, 200.0, 200.0, 34.0, 3.0, 163.0, "confirmed", 22),
            ("B4", "P2", "direct_web", "2026-05-18", "2026-06-01", 1, 5, 5, 200.0, 1000.0, 0.0, 22.0, 978.0, "confirmed", 14),
        ],
    )
    conn.executemany(
        """
        INSERT INTO rate_shop_snapshots
            (property_id, channel_id, stay_date, direct_rate_usd, ota_rate_usd, undercut_usd, is_parity_violation)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            ("P1", "expedia", "2026-06-01", 200.0, 180.0, 20.0, 1),
            ("P2", "booking_com", "2026-06-01", 200.0, 200.0, 0.0, 0),
        ],
    )
    conn.commit()
    conn.close()
    return db_path


def test_discount_bounds_closed_form_math() -> None:
    # Booking.com: 18.5% take vs 2.2% card fee + 2.0% mktg (denom=0.958), 3.0% buffer
    bk_be, bk_safe = compute_discount_bounds(0.185, 0.022, 0.02, 0.03)
    assert bk_be == pytest.approx(round(1.0 - 0.815 / 0.958, 4))
    assert bk_safe == pytest.approx(round(1.0 - 0.845 / 0.958, 4))

    # Expedia: 21.5% take has wider safe promo ceiling than Booking.com
    ex_be, ex_safe = compute_discount_bounds(0.215, 0.022, 0.02, 0.03)
    assert ex_be > bk_be
    assert ex_safe > bk_safe

    # Degenerate direct cost >= 100% returns (0.0, 0.0)
    assert compute_discount_bounds(0.20, 0.50, 0.55, 0.03) == (0.0, 0.0)


def test_channel_guardrails_cover_approved_warning_and_hard_blocks() -> None:
    pol = GuardrailPolicy(min_direct_margin_buffer=0.03)

    ok = evaluate_channel_shift_guardrails("expedia", "Expedia", 0.215, 0.022, 0.02, 0.08, 0.25, pol)
    assert ok.decision == "APPROVED"
    assert ok.approved is True
    assert ok.unit_margin_lift_rate == pytest.approx(0.0964)

    warn = evaluate_channel_shift_guardrails("expedia", "Expedia", 0.215, 0.022, 0.02, 0.13, 0.25, pol)
    assert warn.decision == "APPROVED_WITH_WARNINGS"
    assert warn.approved is True
    assert [w.code for w in warn.soft_warnings] == ["HIGH_PROMO_DILUTION_RISK"]

    buf_breach = evaluate_channel_shift_guardrails("booking_com", "Booking.com", 0.185, 0.022, 0.02, 0.13, 0.25, pol)
    assert buf_breach.decision == "REJECTED"
    assert buf_breach.approved is False
    assert [b.code for b in buf_breach.hard_blocks] == ["MARGIN_BUFFER_BREACHED"]

    neg = evaluate_channel_shift_guardrails("booking_com", "Booking.com", 0.185, 0.022, 0.02, 0.18, 0.25, pol)
    assert neg.decision == "REJECTED"
    assert "NEGATIVE_UNIT_LIFT" in [b.code for b in neg.hard_blocks]

    unrealistic = evaluate_channel_shift_guardrails("expedia", "Expedia", 0.215, 0.022, 0.02, 0.05, 0.75, pol)
    assert unrealistic.decision == "REJECTED"
    assert "UNREALISTIC_SHIFT_SHARE" in [b.code for b in unrealistic.hard_blocks]


def test_optimizer_exact_hand_calculated_selective_routing(tmp_path: Path) -> None:
    db_path = _build_yield_micro_fixture(tmp_path / "yield_exact.db")
    scen = DirectShiftScenario(
        shift_share=0.25,
        direct_promo_discount_rate=0.08,
        direct_marketing_cost_rate=0.02,
        cannibalization_rate=0.25,
        parity_recovery_share=0.50,
    )
    plan = run_yield_simulation(scenario=scen, db_path=db_path)
    by_prop = {p.property_id: p for p in plan.property_plans}

    # P1 (OTA-heavy Resort): approved with FIX_PARITY_BEFORE_PROMO warning
    p1 = by_prop["P1"]
    assert p1.decision == "APPROVED_WITH_WARNINGS"
    assert p1.launch_approved is True
    assert p1.raw_channel_shift_lift_usd == pytest.approx(24.09)
    assert p1.cannibalization_loss_usd == pytest.approx(3.91)
    assert p1.approved_shift_profit_usd == pytest.approx(20.18)
    # Parity erosion ($100) * remaining OTA share (0.75) * recovery (0.50) * OTA keep (0.785) = $29.44
    assert p1.parity_enforcement_net_recovery_usd == pytest.approx(29.44)
    assert p1.total_approved_net_gain_usd == pytest.approx(49.62)
    assert p1.net_revpar_lift_usd == pytest.approx(4.96)
    assert [w.code for w in p1.soft_warnings] == ["FIX_PARITY_BEFORE_PROMO"]

    # P2 (Direct-heavy Boutique): rejected because cannibalization ($19.56) wipes out shift lift ($3.32)
    p2 = by_prop["P2"]
    assert p2.decision == "REJECTED"
    assert p2.launch_approved is False
    assert p2.approved_shift_profit_usd == 0.0
    assert p2.unconstrained_shift_profit_usd < 0.0
    assert [b.code for b in p2.hard_blocks] == ["CANNIBALIZATION_WIPES_OUT_LIFT"]

    # Portfolio rollup counts cannibalization only for approved properties
    assert plan.portfolio_status == "READY_TO_EXECUTE"
    assert plan.approved_properties_count == 1
    assert plan.rejected_properties_count == 1
    assert plan.total_approved_shift_profit_usd == pytest.approx(20.18)
    assert plan.total_cannibalization_loss_usd == pytest.approx(3.91)
    assert plan.total_parity_enforcement_recovery_usd == pytest.approx(29.44)
    assert plan.total_approved_net_gain_usd == pytest.approx(49.62)
    assert plan.portfolio_net_revpar_lift_usd == pytest.approx(2.48)


def test_optimizer_halts_portfolio_when_all_channels_breach_margin_floor(tmp_path: Path) -> None:
    db_path = _build_yield_micro_fixture(tmp_path / "yield_halt.db")
    scen = DirectShiftScenario(
        shift_share=0.25,
        direct_promo_discount_rate=0.18,
        direct_marketing_cost_rate=0.02,
        cannibalization_rate=0.10,
        parity_recovery_share=0.50,
    )
    plan = run_yield_simulation(scenario=scen, db_path=db_path)

    assert plan.portfolio_status == "HALTED_MARGIN_GUARDRAILS"
    assert plan.approved_properties_count == 0
    assert plan.rejected_properties_count == 2
    assert plan.total_approved_shift_profit_usd == 0.0
    assert plan.total_cannibalization_loss_usd == 0.0
    # Because shift did not execute (eff_shift_fraction=0), parity recovery applies to 100% of OTA erosion:
    # $100 * 1.0 * 0.50 * 0.785 = $39.25
    assert plan.total_parity_enforcement_recovery_usd == pytest.approx(39.25)
    assert all("ALL_CHANNELS_BLOCKED" in [b.code for b in p.hard_blocks] for p in plan.property_plans)


def test_direct_shift_scenario_enforces_strict_contract() -> None:
    with pytest.raises(ValidationError):
        DirectShiftScenario.model_validate({"shift_share": 0.25, "invented_param": 1})
    with pytest.raises(ValidationError):
        DirectShiftScenario.model_validate({"shift_share": 0.0})
