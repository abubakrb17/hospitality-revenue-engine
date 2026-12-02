from __future__ import annotations
import sqlite3
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from rev_intel.config import DEFAULT_DB_PATH
from rev_intel.db import get_connection

LeakSeverity = Literal["CRITICAL", "HIGH", "WATCH", "HEALTHY"]


class PropertyLeakBreakdown(BaseModel):
    """3-bucket symbolic OTA leakage audit for a single property."""

    model_config = ConfigDict(extra="forbid")

    property_id: str
    property_name: str
    city: str
    tier: str
    ota_share_pct: float = Field(ge=0.0, le=100.0)
    ota_confirmed_room_nights: int = Field(ge=0)
    ota_gross_revenue_usd: float = Field(ge=0.0)
    ota_commission_paid_usd: float = Field(ge=0.0)
    # Excess cost above what direct_web payment processing would cost on the same gross volume
    excess_ota_distribution_cost_usd: float = Field(ge=0.0)
    parity_violation_rate_pct: float = Field(ge=0.0, le=100.0)
    avg_parity_undercut_usd: float = Field(ge=0.0)
    confirmed_parity_erosion_usd: float = Field(ge=0.0)
    ota_cancel_rate_pct: float = Field(ge=0.0, le=100.0)
    direct_cancel_rate_pct: float = Field(ge=0.0, le=100.0)
    ota_cancelled_revenue_drag_usd: float = Field(ge=0.0)
    # Sum of directly recoverable margin leaks (excess OTA distribution + parity erosion)
    total_economic_leak_usd: float = Field(ge=0.0)
    worst_parity_channel: str
    severity: LeakSeverity


class ChannelParityAudit(BaseModel):
    """Portfolio-wide rate-parity violation profile per OTA channel."""

    model_config = ConfigDict(extra="forbid")

    channel_id: str
    channel_name: str
    total_checks: int = Field(ge=0)
    violation_count: int = Field(ge=0)
    violation_rate_pct: float = Field(ge=0.0, le=100.0)
    avg_undercut_usd: float = Field(ge=0.0)
    max_undercut_usd: float = Field(ge=0.0)
    confirmed_parity_erosion_usd: float = Field(ge=0.0)


class PortfolioLeakageReport(BaseModel):
    """Top-level symbolic OTA leakage decomposition across the portfolio."""

    model_config = ConfigDict(extra="forbid")

    direct_web_fee_rate: float = Field(ge=0.0)
    total_ota_commission_paid_usd: float = Field(ge=0.0)
    total_excess_ota_cost_usd: float = Field(ge=0.0)
    total_confirmed_parity_erosion_usd: float = Field(ge=0.0)
    total_economic_leak_usd: float = Field(ge=0.0)
    total_ota_cancelled_drag_usd: float = Field(ge=0.0)
    critical_properties: list[str]
    channel_parity: list[ChannelParityAudit]
    property_breakdowns: list[PropertyLeakBreakdown]


def _classify_severity(
    ota_share_pct: float,
    parity_violation_rate_pct: float,
    excess_ota_cost_usd: float,
) -> LeakSeverity:
    if (ota_share_pct >= 60.0 and parity_violation_rate_pct >= 30.0) or excess_ota_cost_usd >= 400_000.0:
        return "CRITICAL"
    if ota_share_pct >= 45.0 or parity_violation_rate_pct >= 18.0 or excess_ota_cost_usd >= 250_000.0:
        return "HIGH"
    if ota_share_pct >= 35.0 or parity_violation_rate_pct >= 10.0:
        return "WATCH"
    return "HEALTHY"


def _get_direct_web_fee_rate(conn: sqlite3.Connection) -> float:
    row = conn.execute(
        "SELECT payment_fee_rate FROM channels WHERE channel_id = 'direct_web'"
    ).fetchone()
    return float(row["payment_fee_rate"]) if row is not None else 0.022


def analyze_portfolio_leakage(conn: sqlite3.Connection) -> PortfolioLeakageReport:
    direct_fee = _get_direct_web_fee_rate(conn)

    # 1. Property-level 3-bucket leakage (zero-fan-out CTEs + 1-to-1 snapshot join on check_in)
    prop_rows = conn.execute(
        """
        WITH bk_prop AS (
            SELECT
                b.property_id,
                SUM(CASE WHEN b.status = 'confirmed' THEN b.room_nights ELSE 0 END) AS total_sold_rn,
                SUM(CASE WHEN b.status = 'confirmed' AND c.channel_type = 'ota' THEN b.room_nights ELSE 0 END) AS ota_rn,
                SUM(CASE WHEN b.status = 'confirmed' AND c.channel_type = 'ota' THEN b.gross_revenue_usd ELSE 0.0 END) AS ota_gross,
                SUM(CASE WHEN b.status = 'confirmed' AND c.channel_type = 'ota' THEN b.commission_usd ELSE 0.0 END) AS ota_comm,
                SUM(CASE WHEN b.status = 'confirmed' AND c.channel_type = 'ota' THEN b.payment_fee_usd ELSE 0.0 END) AS ota_fee,
                SUM(CASE WHEN c.channel_type = 'ota' THEN 1 ELSE 0 END) AS ota_total_bk,
                SUM(CASE WHEN c.channel_type = 'ota' AND b.status = 'cancelled' THEN 1 ELSE 0 END) AS ota_canc_bk,
                SUM(CASE WHEN c.channel_type = 'direct' THEN 1 ELSE 0 END) AS dir_total_bk,
                SUM(CASE WHEN c.channel_type = 'direct' AND b.status = 'cancelled' THEN 1 ELSE 0 END) AS dir_canc_bk,
                SUM(CASE WHEN c.channel_type = 'ota' AND b.status = 'cancelled' THEN b.gross_revenue_usd ELSE 0.0 END) AS ota_canc_drag
            FROM bookings b
            JOIN channels c ON b.channel_id = c.channel_id
            GROUP BY b.property_id
        ),
        parity_prop AS (
            SELECT
                property_id,
                COUNT(*) AS checks,
                SUM(is_parity_violation) AS viols,
                COALESCE(AVG(CASE WHEN is_parity_violation = 1 THEN undercut_usd END), 0.0) AS avg_undercut
            FROM rate_shop_snapshots
            GROUP BY property_id
        ),
        parity_erosion AS (
            SELECT
                b.property_id,
                COALESCE(SUM(CASE WHEN r.is_parity_violation = 1 THEN b.room_nights * r.undercut_usd ELSE 0.0 END), 0.0) AS erosion_usd
            FROM bookings b
            JOIN channels c ON b.channel_id = c.channel_id
            JOIN rate_shop_snapshots r
              ON b.property_id = r.property_id
             AND b.channel_id = r.channel_id
             AND b.check_in = r.stay_date
            WHERE b.status = 'confirmed' AND c.channel_type = 'ota'
            GROUP BY b.property_id
        ),
        worst_chan AS (
            SELECT property_id, channel_name
            FROM (
                SELECT
                    r.property_id,
                    c.channel_name,
                    SUM(r.is_parity_violation) AS viols,
                    AVG(CASE WHEN r.is_parity_violation = 1 THEN r.undercut_usd ELSE 0.0 END) AS avg_u,
                    ROW_NUMBER() OVER (
                        PARTITION BY r.property_id
                        ORDER BY SUM(r.is_parity_violation) DESC,
                                 AVG(CASE WHEN r.is_parity_violation = 1 THEN r.undercut_usd ELSE 0.0 END) DESC,
                                 c.channel_name ASC
                    ) AS rn
                FROM rate_shop_snapshots r
                JOIN channels c ON r.channel_id = c.channel_id
                GROUP BY r.property_id, c.channel_name
            )
            WHERE rn = 1
        )
        SELECT
            p.property_id,
            p.name AS property_name,
            p.city,
            p.tier,
            COALESCE(bk.total_sold_rn, 0) AS total_sold_rn,
            COALESCE(bk.ota_rn, 0) AS ota_rn,
            COALESCE(bk.ota_gross, 0.0) AS ota_gross,
            COALESCE(bk.ota_comm, 0.0) AS ota_comm,
            COALESCE(bk.ota_fee, 0.0) AS ota_fee,
            COALESCE(bk.ota_total_bk, 0) AS ota_total_bk,
            COALESCE(bk.ota_canc_bk, 0) AS ota_canc_bk,
            COALESCE(bk.dir_total_bk, 0) AS dir_total_bk,
            COALESCE(bk.dir_canc_bk, 0) AS dir_canc_bk,
            COALESCE(bk.ota_canc_drag, 0.0) AS ota_canc_drag,
            COALESCE(pp.checks, 0) AS parity_checks,
            COALESCE(pp.viols, 0) AS parity_viols,
            COALESCE(pp.avg_undercut, 0.0) AS avg_undercut,
            COALESCE(pe.erosion_usd, 0.0) AS parity_erosion_usd,
            COALESCE(wc.channel_name, 'None') AS worst_parity_channel
        FROM properties p
        LEFT JOIN bk_prop bk ON p.property_id = bk.property_id
        LEFT JOIN parity_prop pp ON p.property_id = pp.property_id
        LEFT JOIN parity_erosion pe ON p.property_id = pe.property_id
        LEFT JOIN worst_chan wc ON p.property_id = wc.property_id
        """
    ).fetchall()

    breakdowns: list[PropertyLeakBreakdown] = []
    for r in prop_rows:
        ota_gross = float(r["ota_gross"])
        ota_comm = float(r["ota_comm"])
        ota_fee = float(r["ota_fee"])
        # Exact counterfactual: OTA distribution cost minus direct_web card fee on identical gross revenue
        excess_cost = max(0.0, (ota_comm + ota_fee) - (ota_gross * direct_fee))
        erosion = float(r["parity_erosion_usd"])
        total_leak = excess_cost + erosion

        total_sold = int(r["total_sold_rn"])
        ota_rn = int(r["ota_rn"])
        ota_share = round(100.0 * ota_rn / total_sold, 2) if total_sold else 0.0
        p_checks = int(r["parity_checks"])
        p_viols = int(r["parity_viols"])
        p_rate = round(100.0 * p_viols / p_checks, 2) if p_checks else 0.0

        ota_tot_b = int(r["ota_total_bk"])
        dir_tot_b = int(r["dir_total_bk"])
        ota_canc_pct = round(100.0 * int(r["ota_canc_bk"]) / ota_tot_b, 2) if ota_tot_b else 0.0
        dir_canc_pct = round(100.0 * int(r["dir_canc_bk"]) / dir_tot_b, 2) if dir_tot_b else 0.0

        sev = _classify_severity(ota_share, p_rate, excess_cost)
        breakdowns.append(
            PropertyLeakBreakdown(
                property_id=r["property_id"],
                property_name=r["property_name"],
                city=r["city"],
                tier=r["tier"],
                ota_share_pct=ota_share,
                ota_confirmed_room_nights=ota_rn,
                ota_gross_revenue_usd=round(ota_gross, 2),
                ota_commission_paid_usd=round(ota_comm, 2),
                excess_ota_distribution_cost_usd=round(excess_cost, 2),
                parity_violation_rate_pct=p_rate,
                avg_parity_undercut_usd=round(float(r["avg_undercut"]), 2),
                confirmed_parity_erosion_usd=round(erosion, 2),
                ota_cancel_rate_pct=ota_canc_pct,
                direct_cancel_rate_pct=dir_canc_pct,
                ota_cancelled_revenue_drag_usd=round(float(r["ota_canc_drag"]), 2),
                total_economic_leak_usd=round(total_leak, 2),
                worst_parity_channel=r["worst_parity_channel"],
                severity=sev,
            )
        )

    breakdowns.sort(key=lambda x: (-x.total_economic_leak_usd, x.property_id))

    # 2. Channel-level rate-parity breakdown
    ch_rows = conn.execute(
        """
        WITH snap AS (
            SELECT
                r.channel_id,
                c.channel_name,
                COUNT(*) AS total_checks,
                SUM(r.is_parity_violation) AS violation_count,
                COALESCE(AVG(CASE WHEN r.is_parity_violation = 1 THEN r.undercut_usd END), 0.0) AS avg_undercut,
                COALESCE(MAX(CASE WHEN r.is_parity_violation = 1 THEN r.undercut_usd END), 0.0) AS max_undercut
            FROM rate_shop_snapshots r
            JOIN channels c ON r.channel_id = c.channel_id
            GROUP BY r.channel_id, c.channel_name
        ),
        eros AS (
            SELECT
                b.channel_id,
                COALESCE(SUM(CASE WHEN r.is_parity_violation = 1 THEN b.room_nights * r.undercut_usd ELSE 0.0 END), 0.0) AS erosion_usd
            FROM bookings b
            JOIN rate_shop_snapshots r
              ON b.property_id = r.property_id
             AND b.channel_id = r.channel_id
             AND b.check_in = r.stay_date
            WHERE b.status = 'confirmed'
            GROUP BY b.channel_id
        )
        SELECT
            s.channel_id,
            s.channel_name,
            s.total_checks,
            s.violation_count,
            s.avg_undercut,
            s.max_undercut,
            COALESCE(e.erosion_usd, 0.0) AS erosion_usd
        FROM snap s
        LEFT JOIN eros e ON s.channel_id = e.channel_id
        ORDER BY erosion_usd DESC, s.channel_id ASC
        """
    ).fetchall()

    channel_parity = [
        ChannelParityAudit(
            channel_id=r["channel_id"],
            channel_name=r["channel_name"],
            total_checks=int(r["total_checks"]),
            violation_count=int(r["violation_count"]),
            violation_rate_pct=round(100.0 * int(r["violation_count"]) / int(r["total_checks"]), 2)
            if int(r["total_checks"])
            else 0.0,
            avg_undercut_usd=round(float(r["avg_undercut"]), 2),
            max_undercut_usd=round(float(r["max_undercut"]), 2),
            confirmed_parity_erosion_usd=round(float(r["erosion_usd"]), 2),
        )
        for r in ch_rows
    ]

    return PortfolioLeakageReport(
        direct_web_fee_rate=direct_fee,
        total_ota_commission_paid_usd=round(sum(p.ota_commission_paid_usd for p in breakdowns), 2),
        total_excess_ota_cost_usd=round(sum(p.excess_ota_distribution_cost_usd for p in breakdowns), 2),
        total_confirmed_parity_erosion_usd=round(sum(p.confirmed_parity_erosion_usd for p in breakdowns), 2),
        total_economic_leak_usd=round(sum(p.total_economic_leak_usd for p in breakdowns), 2),
        total_ota_cancelled_drag_usd=round(sum(p.ota_cancelled_revenue_drag_usd for p in breakdowns), 2),
        critical_properties=[p.property_id for p in breakdowns if p.severity == "CRITICAL"],
        channel_parity=channel_parity,
        property_breakdowns=breakdowns,
    )


def load_leakage_report(db_path: Path = DEFAULT_DB_PATH) -> PortfolioLeakageReport:
    with get_connection(db_path, read_only=True) as conn:
        return analyze_portfolio_leakage(conn)
