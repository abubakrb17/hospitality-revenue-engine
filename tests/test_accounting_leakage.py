from __future__ import annotations
from pathlib import Path
import pytest
from rev_intel.accounting import load_accounting_snapshot
from rev_intel.db import get_connection, init_schema
from rev_intel.leakage import _classify_severity, load_leakage_report


def _build_two_property_fixture(db_path: Path) -> Path:
    """Hand-calculable 2-property DB with unequal sizes to verify weighted rollups & 3-bucket leaks."""
    conn = get_connection(db_path, read_only=False)
    init_schema(conn)

    conn.executemany(
        "INSERT INTO properties VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("P1", "Big Leak Resort", "Limassol", "Resort", 20, 4.7),
            ("P2", "Small Direct Boutique", "Kyrenia", "Boutique", 5, 4.8),
        ],
    )
    conn.executemany(
        "INSERT INTO daily_inventory VALUES (?, ?, ?, ?, ?)",
        [
            ("P1", "2026-06-01", 20, 200.0, "Peak"),
            ("P2", "2026-06-01", 5, 100.0, "Peak"),
        ],
    )
    # P1:
    #   B1 expedia confirmed: 16 RN @ $180 = $2880 gross | $576 comm (20%) | $43.20 fee (1.5%) | $2260.80 net
    #      Direct-web fee on $2880 (2.2%) = $63.36 -> Excess OTA Cost = $619.20 - $63.36 = $555.84
    #   B2 expedia cancelled:  2 RN @ $180 = $360 gross drag (excluded from confirmed KPIs & parity erosion)
    # P2:
    #   B3 direct_web confirmed: 2 RN @ $100 = $200 gross | $0 comm | $4.40 fee (2.2%) | $195.60 net
    conn.executemany(
        "INSERT INTO bookings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("B1", "P1", "expedia", "2026-05-01", "2026-06-01", 1, 16, 16, 180.0, 2880.0, 576.0, 43.20, 2260.80, "confirmed", 31),
            ("B2", "P1", "expedia", "2026-05-02", "2026-06-01", 1, 2, 2, 180.0, 360.0, 72.0, 5.40, 282.60, "cancelled", 30),
            ("B3", "P2", "direct_web", "2026-05-20", "2026-06-01", 1, 2, 2, 100.0, 200.0, 0.0, 4.40, 195.60, "confirmed", 12),
        ],
    )
    # Rate shop:
    #   P1 expedia: $20 undercut (violation=1) -> Confirmed Parity Erosion = 16 RN * $20 = $320.00
    #   P1 booking_com: -$2 undercut (violation=0) -> P1 violation rate = 50.0%
    #   P2 expedia: $0 undercut (violation=0) -> P2 violation rate = 0.0%
    conn.executemany(
        """
        INSERT INTO rate_shop_snapshots
            (property_id, channel_id, stay_date, direct_rate_usd, ota_rate_usd, undercut_usd, is_parity_violation)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            ("P1", "expedia", "2026-06-01", 200.0, 180.0, 20.0, 1),
            ("P1", "booking_com", "2026-06-01", 200.0, 202.0, -2.0, 0),
            ("P2", "expedia", "2026-06-01", 100.0, 100.0, 0.0, 0),
        ],
    )
    conn.commit()
    conn.close()
    return db_path


def test_weighted_portfolio_kpis_do_not_average_averages(tmp_path: Path) -> None:
    db_path = _build_two_property_fixture(tmp_path / "weighted.db")
    portfolio, props, channels = load_accounting_snapshot(db_path)

    # Unweighted occupancy average would be (80% + 40%) / 2 = 60%; exact weighted is 18 / 25 = 72%
    assert portfolio.property_count == 2
    assert portfolio.total_rooms == 25
    assert portfolio.available_room_nights == 25
    assert portfolio.sold_room_nights == 18
    assert portfolio.occupancy_pct == pytest.approx(72.0)

    # Unweighted Gross RevPAR avg would be ($144 + $40) / 2 = $92; exact weighted is $3080 / 25 = $123.20
    assert portfolio.gross_revenue_usd == pytest.approx(3080.00)
    assert portfolio.net_revenue_usd == pytest.approx(2456.40)
    assert portfolio.gross_revpar_usd == pytest.approx(123.20)
    assert portfolio.net_revpar_usd == pytest.approx(98.26)
    assert portfolio.revpar_erosion_usd == pytest.approx(24.94)
    assert portfolio.total_distribution_cost_usd == pytest.approx(623.60)
    assert portfolio.ota_commission_leak_usd == pytest.approx(576.00)
    assert portfolio.cancelled_revenue_drag_usd == pytest.approx(360.00)
    # Direct net ADR ($97.80) - OTA net ADR ($141.30) = -$43.50 (preserves sign)
    assert portfolio.direct_vs_ota_net_adr_spread_usd == pytest.approx(-43.50)

    by_prop = {p.property_id: p for p in props}
    assert by_prop["P1"].revpar_erosion_usd == pytest.approx(30.96)
    assert by_prop["P2"].revpar_erosion_usd == pytest.approx(0.88)

    by_chan = {c.channel_id: c for c in channels}
    assert by_chan["expedia"].cancel_rate_pct == pytest.approx(50.0)
    assert by_chan["expedia"].effective_take_rate_pct == pytest.approx(21.5)
    assert by_chan["direct_web"].effective_take_rate_pct == pytest.approx(2.2)


def test_leakage_decomposition_exact_excess_cost_and_parity_erosion(tmp_path: Path) -> None:
    db_path = _build_two_property_fixture(tmp_path / "leak.db")
    report = load_leakage_report(db_path)

    assert report.direct_web_fee_rate == pytest.approx(0.022)
    assert report.total_ota_commission_paid_usd == pytest.approx(576.00)
    assert report.total_excess_ota_cost_usd == pytest.approx(555.84)
    # Cancelled B2 must NOT inflate parity erosion (16 confirmed RN * $20 = $320, not 18 * $20 = $360)
    assert report.total_confirmed_parity_erosion_usd == pytest.approx(320.00)
    assert report.total_economic_leak_usd == pytest.approx(875.84)
    assert report.total_ota_cancelled_drag_usd == pytest.approx(360.00)
    assert report.critical_properties == ["P1"]

    by_prop = {p.property_id: p for p in report.property_breakdowns}
    assert by_prop["P1"].severity == "CRITICAL"
    assert by_prop["P1"].excess_ota_distribution_cost_usd == pytest.approx(555.84)
    assert by_prop["P1"].confirmed_parity_erosion_usd == pytest.approx(320.00)
    assert by_prop["P1"].worst_parity_channel == "Expedia"
    assert by_prop["P1"].ota_cancel_rate_pct == pytest.approx(50.0)

    assert by_prop["P2"].severity == "HEALTHY"
    assert by_prop["P2"].total_economic_leak_usd == pytest.approx(0.0)

    by_parity = {c.channel_id: c for c in report.channel_parity}
    assert by_parity["expedia"].violation_count == 1
    assert by_parity["expedia"].violation_rate_pct == pytest.approx(50.0)
    assert by_parity["expedia"].confirmed_parity_erosion_usd == pytest.approx(320.00)
    assert by_parity["booking_com"].violation_count == 0


def test_leak_severity_classification_boundaries() -> None:
    assert _classify_severity(65.0, 35.0, 120_000.0) == "CRITICAL"
    assert _classify_severity(30.0, 5.0, 420_000.0) == "CRITICAL"
    assert _classify_severity(50.0, 15.0, 180_000.0) == "HIGH"
    assert _classify_severity(38.0, 8.0, 90_000.0) == "WATCH"
    assert _classify_severity(28.0, 4.0, 80_000.0) == "HEALTHY"
