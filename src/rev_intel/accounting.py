from __future__ import annotations
import sqlite3
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field
from rev_intel.config import DEFAULT_DB_PATH
from rev_intel.db import get_connection


class PropertyKPI(BaseModel):
    """Exact symbolic KPIs for a single property."""

    model_config = ConfigDict(extra="forbid")

    property_id: str
    property_name: str
    city: str
    tier: str
    total_rooms: int = Field(gt=0)
    available_room_nights: int = Field(ge=0)
    sold_room_nights: int = Field(ge=0)
    occupancy_pct: float = Field(ge=0.0, le=100.0)
    gross_adr_usd: float = Field(ge=0.0)
    net_adr_usd: float = Field(ge=0.0)
    gross_revpar_usd: float = Field(ge=0.0)
    net_revpar_usd: float = Field(ge=0.0)
    revpar_erosion_usd: float = Field(ge=0.0)
    gross_revenue_usd: float = Field(ge=0.0)
    net_revenue_usd: float = Field(ge=0.0)
    ota_commission_leak_usd: float = Field(ge=0.0)
    ota_share_pct: float = Field(ge=0.0, le=100.0)
    direct_share_pct: float = Field(ge=0.0, le=100.0)
    cancelled_revenue_drag_usd: float = Field(ge=0.0)
    parity_violation_rate_pct: float = Field(ge=0.0, le=100.0)
    avg_undercut_usd: float = Field(ge=0.0)


class ChannelPnLSummary(BaseModel):
    """Portfolio-wide P&L aggregated by booking channel."""

    model_config = ConfigDict(extra="forbid")

    channel_id: str
    channel_name: str
    channel_type: str
    commission_rate: float = Field(ge=0.0)
    payment_fee_rate: float = Field(ge=0.0)
    total_bookings: int = Field(ge=0)
    confirmed_bookings: int = Field(ge=0)
    cancelled_bookings: int = Field(ge=0)
    cancel_rate_pct: float = Field(ge=0.0, le=100.0)
    confirmed_room_nights: int = Field(ge=0)
    room_night_share_pct: float = Field(ge=0.0, le=100.0)
    gross_revenue_usd: float = Field(ge=0.0)
    commission_usd: float = Field(ge=0.0)
    payment_fee_usd: float = Field(ge=0.0)
    net_revenue_usd: float = Field(ge=0.0)
    effective_take_rate_pct: float = Field(ge=0.0, le=100.0)
    gross_adr_usd: float = Field(ge=0.0)
    net_adr_usd: float = Field(ge=0.0)
    cancelled_revenue_drag_usd: float = Field(ge=0.0)


class PortfolioKPI(BaseModel):
    """Exact numerator/denominator weighted KPIs across the full hotel portfolio."""

    model_config = ConfigDict(extra="forbid")

    property_count: int = Field(ge=0)
    total_rooms: int = Field(ge=0)
    available_room_nights: int = Field(ge=0)
    sold_room_nights: int = Field(ge=0)
    occupancy_pct: float = Field(ge=0.0, le=100.0)
    gross_adr_usd: float = Field(ge=0.0)
    net_adr_usd: float = Field(ge=0.0)
    gross_revpar_usd: float = Field(ge=0.0)
    net_revpar_usd: float = Field(ge=0.0)
    revpar_erosion_usd: float = Field(ge=0.0)
    gross_revenue_usd: float = Field(ge=0.0)
    net_revenue_usd: float = Field(ge=0.0)
    total_distribution_cost_usd: float = Field(ge=0.0)
    blended_take_rate_pct: float = Field(ge=0.0, le=100.0)
    ota_commission_leak_usd: float = Field(ge=0.0)
    ota_share_pct: float = Field(ge=0.0, le=100.0)
    direct_share_pct: float = Field(ge=0.0, le=100.0)
    direct_vs_ota_net_adr_spread_usd: float
    cancelled_revenue_drag_usd: float = Field(ge=0.0)


def _safe_div(num: float, den: float) -> float:
    return (num / den) if den else 0.0


def fetch_property_kpis(conn: sqlite3.Connection) -> list[PropertyKPI]:
    rows = conn.execute(
        "SELECT * FROM v_property_kpis ORDER BY ota_commission_leak_usd DESC, property_id ASC"
    ).fetchall()
    result: list[PropertyKPI] = []
    for r in rows:
        g_revpar = float(r["gross_revpar_usd"] or 0.0)
        n_revpar = float(r["net_revpar_usd"] or 0.0)
        result.append(
            PropertyKPI(
                property_id=r["property_id"],
                property_name=r["property_name"],
                city=r["city"],
                tier=r["tier"],
                total_rooms=int(r["total_rooms"]),
                available_room_nights=int(r["available_room_nights"]),
                sold_room_nights=int(r["sold_room_nights"]),
                occupancy_pct=float(r["occupancy_pct"] or 0.0),
                gross_adr_usd=float(r["gross_adr_usd"] or 0.0),
                net_adr_usd=float(r["net_adr_usd"] or 0.0),
                gross_revpar_usd=g_revpar,
                net_revpar_usd=n_revpar,
                revpar_erosion_usd=round(max(0.0, g_revpar - n_revpar), 2),
                gross_revenue_usd=float(r["gross_revenue_usd"] or 0.0),
                net_revenue_usd=float(r["net_revenue_usd"] or 0.0),
                ota_commission_leak_usd=float(r["ota_commission_leak_usd"] or 0.0),
                ota_share_pct=float(r["ota_share_pct"] or 0.0),
                direct_share_pct=float(r["direct_share_pct"] or 0.0),
                cancelled_revenue_drag_usd=float(r["cancelled_revenue_drag_usd"] or 0.0),
                parity_violation_rate_pct=float(r["parity_violation_rate_pct"] or 0.0),
                avg_undercut_usd=float(r["avg_undercut_usd"] or 0.0),
            )
        )
    return result


def fetch_channel_pnl(conn: sqlite3.Connection) -> list[ChannelPnLSummary]:
    rows = conn.execute(
        """
        SELECT
            c.channel_id,
            c.channel_name,
            c.channel_type,
            c.commission_rate,
            c.payment_fee_rate,
            COUNT(b.booking_id) AS total_bookings,
            SUM(CASE WHEN b.status = 'confirmed' THEN 1 ELSE 0 END) AS confirmed_bookings,
            SUM(CASE WHEN b.status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled_bookings,
            COALESCE(SUM(CASE WHEN b.status = 'confirmed' THEN b.room_nights ELSE 0 END), 0) AS confirmed_room_nights,
            COALESCE(SUM(CASE WHEN b.status = 'confirmed' THEN b.gross_revenue_usd ELSE 0.0 END), 0.0) AS gross_revenue_usd,
            COALESCE(SUM(CASE WHEN b.status = 'confirmed' THEN b.commission_usd ELSE 0.0 END), 0.0) AS commission_usd,
            COALESCE(SUM(CASE WHEN b.status = 'confirmed' THEN b.payment_fee_usd ELSE 0.0 END), 0.0) AS payment_fee_usd,
            COALESCE(SUM(CASE WHEN b.status = 'confirmed' THEN b.net_revenue_usd ELSE 0.0 END), 0.0) AS net_revenue_usd,
            COALESCE(SUM(CASE WHEN b.status = 'cancelled' THEN b.gross_revenue_usd ELSE 0.0 END), 0.0) AS cancelled_revenue_drag_usd
        FROM channels c
        LEFT JOIN bookings b ON c.channel_id = b.channel_id
        GROUP BY c.channel_id, c.channel_name, c.channel_type, c.commission_rate, c.payment_fee_rate
        ORDER BY gross_revenue_usd DESC, c.channel_id ASC
        """
    ).fetchall()

    total_rn = sum(int(r["confirmed_room_nights"]) for r in rows)
    summaries: list[ChannelPnLSummary] = []
    for r in rows:
        tot_b = int(r["total_bookings"])
        canc_b = int(r["cancelled_bookings"])
        rn = int(r["confirmed_room_nights"])
        gross = float(r["gross_revenue_usd"])
        comm = float(r["commission_usd"])
        fee = float(r["payment_fee_usd"])
        net = float(r["net_revenue_usd"])
        summaries.append(
            ChannelPnLSummary(
                channel_id=r["channel_id"],
                channel_name=r["channel_name"],
                channel_type=r["channel_type"],
                commission_rate=float(r["commission_rate"]),
                payment_fee_rate=float(r["payment_fee_rate"]),
                total_bookings=tot_b,
                confirmed_bookings=int(r["confirmed_bookings"]),
                cancelled_bookings=canc_b,
                cancel_rate_pct=round(100.0 * _safe_div(canc_b, tot_b), 2),
                confirmed_room_nights=rn,
                room_night_share_pct=round(100.0 * _safe_div(rn, total_rn), 2),
                gross_revenue_usd=round(gross, 2),
                commission_usd=round(comm, 2),
                payment_fee_usd=round(fee, 2),
                net_revenue_usd=round(net, 2),
                effective_take_rate_pct=round(100.0 * _safe_div(comm + fee, gross), 2),
                gross_adr_usd=round(_safe_div(gross, rn), 2),
                net_adr_usd=round(_safe_div(net, rn), 2),
                cancelled_revenue_drag_usd=round(float(r["cancelled_revenue_drag_usd"]), 2),
            )
        )
    return summaries


def compute_portfolio_kpis(conn: sqlite3.Connection) -> PortfolioKPI:
    props = fetch_property_kpis(conn)
    channels = fetch_channel_pnl(conn)

    avail_rn = sum(p.available_room_nights for p in props)
    sold_rn = sum(p.sold_room_nights for p in props)
    gross_rev = sum(p.gross_revenue_usd for p in props)
    net_rev = sum(p.net_revenue_usd for p in props)
    ota_comm = sum(p.ota_commission_leak_usd for p in props)
    cancel_drag = sum(p.cancelled_revenue_drag_usd for p in props)
    dist_cost = max(0.0, gross_rev - net_rev)

    ota_rn = sum(c.confirmed_room_nights for c in channels if c.channel_type == "ota")
    direct_rn = sum(c.confirmed_room_nights for c in channels if c.channel_type == "direct")
    ota_net = sum(c.net_revenue_usd for c in channels if c.channel_type == "ota")
    direct_net = sum(c.net_revenue_usd for c in channels if c.channel_type == "direct")

    gross_revpar = round(_safe_div(gross_rev, avail_rn), 2)
    net_revpar = round(_safe_div(net_rev, avail_rn), 2)
    direct_net_adr = _safe_div(direct_net, direct_rn)
    ota_net_adr = _safe_div(ota_net, ota_rn)

    return PortfolioKPI(
        property_count=len(props),
        total_rooms=sum(p.total_rooms for p in props),
        available_room_nights=avail_rn,
        sold_room_nights=sold_rn,
        occupancy_pct=round(100.0 * _safe_div(sold_rn, avail_rn), 2),
        gross_adr_usd=round(_safe_div(gross_rev, sold_rn), 2),
        net_adr_usd=round(_safe_div(net_rev, sold_rn), 2),
        gross_revpar_usd=gross_revpar,
        net_revpar_usd=net_revpar,
        revpar_erosion_usd=round(max(0.0, gross_revpar - net_revpar), 2),
        gross_revenue_usd=round(gross_rev, 2),
        net_revenue_usd=round(net_rev, 2),
        total_distribution_cost_usd=round(dist_cost, 2),
        blended_take_rate_pct=round(100.0 * _safe_div(dist_cost, gross_rev), 2),
        ota_commission_leak_usd=round(ota_comm, 2),
        ota_share_pct=round(100.0 * _safe_div(ota_rn, sold_rn), 2),
        direct_share_pct=round(100.0 * _safe_div(direct_rn, sold_rn), 2),
        direct_vs_ota_net_adr_spread_usd=round(direct_net_adr - ota_net_adr, 2),
        cancelled_revenue_drag_usd=round(cancel_drag, 2),
    )


def load_accounting_snapshot(
    db_path: Path = DEFAULT_DB_PATH,
) -> tuple[PortfolioKPI, list[PropertyKPI], list[ChannelPnLSummary]]:
    with get_connection(db_path, read_only=True) as conn:
        return (
            compute_portfolio_kpis(conn),
            fetch_property_kpis(conn),
            fetch_channel_pnl(conn),
        )
