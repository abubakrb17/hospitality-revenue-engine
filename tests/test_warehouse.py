from __future__ import annotations
import sqlite3
from datetime import date
from pathlib import Path
import pytest
from rev_intel.db import get_connection, get_schema_ddl, init_schema
from rev_intel.generator import build_portfolio_db


def _build_micro_warehouse(db_path: Path) -> Path:
    """Create a hand-calculable 1-property, 10-room, 2-day (20 avail room-nights) DB."""
    conn = get_connection(db_path, read_only=False)
    init_schema(conn)

    conn.execute(
        "INSERT INTO properties VALUES ('P1', 'Test Hotel', 'Nicosia', 'Urban', 10, 4.5)"
    )
    conn.executemany(
        "INSERT INTO daily_inventory VALUES (?, ?, ?, ?, ?)",
        [
            ("P1", "2026-06-01", 10, 200.0, "Peak"),
            ("P1", "2026-06-02", 10, 200.0, "Peak"),
        ],
    )
    # 3 bookings:
    # 1. direct_web confirmed: 4 RN @ $200 = $800 gross | $0 comm | $17.60 fee (2.2%) | $782.40 net
    # 2. expedia confirmed:    6 RN @ $180 = $1080 gross | $216 comm (20%) | $16.20 fee (1.5%) | $847.80 net
    # 3. booking_com cancelled: 2 RN @ $190 = $380 gross drag (excluded from confirmed KPIs & OTA leak)
    conn.executemany(
        """
        INSERT INTO bookings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            ("B1", "P1", "direct_web", "2026-05-20", "2026-06-01", 2, 2, 4, 200.0, 800.0, 0.0, 17.60, 782.40, "confirmed", 12),
            ("B2", "P1", "expedia", "2026-05-10", "2026-06-01", 2, 3, 6, 180.0, 1080.0, 216.0, 16.20, 847.80, "confirmed", 22),
            ("B3", "P1", "booking_com", "2026-05-05", "2026-06-02", 1, 2, 2, 190.0, 380.0, 64.60, 5.70, 309.70, "cancelled", 28),
        ],
    )
    # 2 rate-shop snapshots: 1 parity violation ($15 undercut), 1 clean (-$2 undercut)
    conn.executemany(
        """
        INSERT INTO rate_shop_snapshots
            (property_id, channel_id, stay_date, direct_rate_usd, ota_rate_usd, undercut_usd, is_parity_violation)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            ("P1", "expedia", "2026-06-01", 200.0, 185.0, 15.0, 1),
            ("P1", "booking_com", "2026-06-02", 200.0, 202.0, -2.0, 0),
        ],
    )
    conn.commit()
    conn.close()
    return db_path


def test_micro_warehouse_views_match_hand_calculated_accounting(tmp_path: Path) -> None:
    db_path = _build_micro_warehouse(tmp_path / "micro.db")
    with get_connection(db_path, read_only=True) as conn:
        kpi = dict(conn.execute("SELECT * FROM v_property_kpis WHERE property_id = 'P1'").fetchone())
        pnl_rows = {
            r["channel_id"]: dict(r)
            for r in conn.execute("SELECT * FROM v_channel_pnl WHERE property_id = 'P1'").fetchall()
        }

    # Exact zero-fan-out property KPIs
    assert kpi["available_room_nights"] == 20
    assert kpi["sold_room_nights"] == 10
    assert kpi["occupancy_pct"] == pytest.approx(50.0)
    assert kpi["gross_revenue_usd"] == pytest.approx(1880.00)
    assert kpi["net_revenue_usd"] == pytest.approx(1630.20)
    assert kpi["ota_commission_leak_usd"] == pytest.approx(216.00)
    assert kpi["gross_adr_usd"] == pytest.approx(188.00)
    assert kpi["net_adr_usd"] == pytest.approx(163.02)
    assert kpi["gross_revpar_usd"] == pytest.approx(94.00)
    assert kpi["net_revpar_usd"] == pytest.approx(81.51)
    assert kpi["ota_share_pct"] == pytest.approx(60.0)
    assert kpi["direct_share_pct"] == pytest.approx(40.0)
    assert kpi["cancelled_revenue_drag_usd"] == pytest.approx(380.00)
    assert kpi["parity_violation_rate_pct"] == pytest.approx(50.0)
    assert kpi["avg_undercut_usd"] == pytest.approx(15.00)

    # Exact channel-level P&L breakdown
    assert pnl_rows["expedia"]["net_adr_usd"] == pytest.approx(141.30)
    assert pnl_rows["direct_web"]["net_adr_usd"] == pytest.approx(195.60)
    assert pnl_rows["booking_com"]["cancel_rate_pct"] == pytest.approx(100.0)
    assert pnl_rows["booking_com"]["confirmed_room_nights"] == 0
    assert pnl_rows["booking_com"]["cancelled_revenue_drag_usd"] == pytest.approx(380.00)


def test_schema_enforces_foreign_keys_and_check_constraints(tmp_path: Path) -> None:
    db_path = _build_micro_warehouse(tmp_path / "constraints.db")
    with get_connection(db_path, read_only=False) as conn:
        # 1. Invalid room_nights != nights * rooms_booked
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO bookings VALUES ('BAD1', 'P1', 'direct_web', '2026-05-01', '2026-06-01', 2, 2, 5, 200.0, 1000.0, 0.0, 22.0, 978.0, 'confirmed', 10)"
            )
        # 2. Non-existent property foreign key
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO bookings VALUES ('BAD2', 'NO_PROP', 'direct_web', '2026-05-01', '2026-06-01', 1, 1, 1, 200.0, 200.0, 0.0, 4.4, 195.6, 'confirmed', 10)"
            )
        # 3. Invalid booking status
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO bookings VALUES ('BAD3', 'P1', 'direct_web', '2026-05-01', '2026-06-01', 1, 1, 1, 200.0, 200.0, 0.0, 4.4, 195.6, 'pending', 10)"
            )


def test_read_only_connection_blocks_all_writes(tmp_path: Path) -> None:
    db_path = _build_micro_warehouse(tmp_path / "ro.db")
    with get_connection(db_path, read_only=True) as conn:
        assert "CREATE VIEW v_property_kpis" in get_schema_ddl(conn)
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM bookings WHERE booking_id = 'B1'")
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("UPDATE properties SET total_rooms = 999 WHERE property_id = 'P1'")


def test_portfolio_generator_is_deterministic_and_preserves_capacity(tmp_path: Path) -> None:
    db_a = tmp_path / "run_a.db"
    db_b = tmp_path / "run_b.db"
    counts_a = build_portfolio_db(db_a, start_date=date(2026, 6, 1), days=14, seed=123)
    counts_b = build_portfolio_db(db_b, start_date=date(2026, 6, 1), days=14, seed=123)

    assert counts_a == counts_b
    assert counts_a["properties"] == 12
    assert counts_a["daily_inventory"] == 12 * 14
    assert counts_a["rate_shop_snapshots"] == 12 * 14 * 3

    with get_connection(db_a, read_only=True) as conn:
        rows = conn.execute("SELECT * FROM v_property_kpis").fetchall()
    assert len(rows) == 12
    for r in rows:
        assert 0.0 < r["occupancy_pct"] <= 100.0
        assert r["net_revpar_usd"] < r["gross_revpar_usd"]
        assert r["ota_commission_leak_usd"] > 0.0
