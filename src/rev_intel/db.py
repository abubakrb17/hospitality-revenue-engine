from __future__ import annotations
import sqlite3
from pathlib import Path
from rev_intel.config import DEFAULT_CHANNELS, DEFAULT_DB_PATH

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS properties (
    property_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    tier TEXT NOT NULL CHECK (tier IN ('Urban', 'Resort', 'Boutique')),
    total_rooms INTEGER NOT NULL CHECK (total_rooms > 0),
    star_rating REAL NOT NULL CHECK (star_rating BETWEEN 1.0 AND 5.0)
);

CREATE TABLE IF NOT EXISTS channels (
    channel_id TEXT PRIMARY KEY,
    channel_name TEXT NOT NULL,
    channel_type TEXT NOT NULL CHECK (channel_type IN ('direct', 'ota', 'corporate')),
    commission_rate REAL NOT NULL CHECK (commission_rate BETWEEN 0.0 AND 0.5),
    payment_fee_rate REAL NOT NULL CHECK (payment_fee_rate BETWEEN 0.0 AND 0.2)
);

CREATE TABLE IF NOT EXISTS daily_inventory (
    property_id TEXT NOT NULL,
    stay_date TEXT NOT NULL,
    available_rooms INTEGER NOT NULL CHECK (available_rooms > 0),
    bar_direct_usd REAL NOT NULL CHECK (bar_direct_usd > 0),
    season_band TEXT NOT NULL CHECK (season_band IN ('Low', 'Shoulder', 'Peak')),
    PRIMARY KEY (property_id, stay_date),
    FOREIGN KEY (property_id) REFERENCES properties(property_id)
);

CREATE TABLE IF NOT EXISTS bookings (
    booking_id TEXT PRIMARY KEY,
    property_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    booked_at TEXT NOT NULL,
    check_in TEXT NOT NULL,
    nights INTEGER NOT NULL CHECK (nights >= 1),
    rooms_booked INTEGER NOT NULL CHECK (rooms_booked >= 1),
    room_nights INTEGER NOT NULL,
    gross_adr_usd REAL NOT NULL CHECK (gross_adr_usd > 0),
    gross_revenue_usd REAL NOT NULL CHECK (gross_revenue_usd >= 0),
    commission_usd REAL NOT NULL CHECK (commission_usd >= 0),
    payment_fee_usd REAL NOT NULL CHECK (payment_fee_usd >= 0),
    net_revenue_usd REAL NOT NULL CHECK (net_revenue_usd >= 0),
    status TEXT NOT NULL CHECK (status IN ('confirmed', 'cancelled', 'no_show')),
    lead_time_days INTEGER NOT NULL CHECK (lead_time_days >= 0),
    CHECK (room_nights = nights * rooms_booked),
    FOREIGN KEY (property_id) REFERENCES properties(property_id),
    FOREIGN KEY (channel_id) REFERENCES channels(channel_id)
);

CREATE TABLE IF NOT EXISTS rate_shop_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    property_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    stay_date TEXT NOT NULL,
    direct_rate_usd REAL NOT NULL CHECK (direct_rate_usd > 0),
    ota_rate_usd REAL NOT NULL CHECK (ota_rate_usd > 0),
    undercut_usd REAL NOT NULL,
    is_parity_violation INTEGER NOT NULL CHECK (is_parity_violation IN (0, 1)),
    UNIQUE (property_id, channel_id, stay_date),
    FOREIGN KEY (property_id) REFERENCES properties(property_id),
    FOREIGN KEY (channel_id) REFERENCES channels(channel_id)
);

CREATE INDEX IF NOT EXISTS idx_bookings_prop_status ON bookings (property_id, status);
CREATE INDEX IF NOT EXISTS idx_bookings_chan_status ON bookings (channel_id, status);
CREATE INDEX IF NOT EXISTS idx_bookings_checkin ON bookings (check_in);
CREATE INDEX IF NOT EXISTS idx_parity_prop_flag ON rate_shop_snapshots (property_id, is_parity_violation);

CREATE VIEW IF NOT EXISTS v_channel_pnl AS
SELECT
    b.property_id,
    p.name AS property_name,
    p.tier AS property_tier,
    b.channel_id,
    c.channel_name,
    c.channel_type,
    c.commission_rate,
    COUNT(*) AS total_bookings,
    SUM(CASE WHEN b.status = 'confirmed' THEN 1 ELSE 0 END) AS confirmed_bookings,
    SUM(CASE WHEN b.status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled_bookings,
    ROUND(100.0 * SUM(CASE WHEN b.status = 'cancelled' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 2) AS cancel_rate_pct,
    SUM(CASE WHEN b.status = 'confirmed' THEN b.room_nights ELSE 0 END) AS confirmed_room_nights,
    ROUND(SUM(CASE WHEN b.status = 'confirmed' THEN b.gross_revenue_usd ELSE 0.0 END), 2) AS gross_revenue_usd,
    ROUND(SUM(CASE WHEN b.status = 'confirmed' THEN b.commission_usd ELSE 0.0 END), 2) AS commission_usd,
    ROUND(SUM(CASE WHEN b.status = 'confirmed' THEN b.payment_fee_usd ELSE 0.0 END), 2) AS payment_fee_usd,
    ROUND(SUM(CASE WHEN b.status = 'confirmed' THEN b.net_revenue_usd ELSE 0.0 END), 2) AS net_revenue_usd,
    ROUND(SUM(CASE WHEN b.status = 'cancelled' THEN b.gross_revenue_usd ELSE 0.0 END), 2) AS cancelled_revenue_drag_usd,
    ROUND(
        SUM(CASE WHEN b.status = 'confirmed' THEN b.gross_revenue_usd ELSE 0.0 END)
        / NULLIF(SUM(CASE WHEN b.status = 'confirmed' THEN b.room_nights ELSE 0 END), 0),
        2
    ) AS gross_adr_usd,
    ROUND(
        SUM(CASE WHEN b.status = 'confirmed' THEN b.net_revenue_usd ELSE 0.0 END)
        / NULLIF(SUM(CASE WHEN b.status = 'confirmed' THEN b.room_nights ELSE 0 END), 0),
        2
    ) AS net_adr_usd
FROM bookings b
JOIN properties p ON b.property_id = p.property_id
JOIN channels c ON b.channel_id = c.channel_id
GROUP BY b.property_id, p.name, p.tier, b.channel_id, c.channel_name, c.channel_type, c.commission_rate;

CREATE VIEW IF NOT EXISTS v_property_kpis AS
WITH inv AS (
    SELECT
        property_id,
        COUNT(*) AS operating_days,
        SUM(available_rooms) AS available_room_nights,
        ROUND(AVG(bar_direct_usd), 2) AS avg_bar_direct_usd
    FROM daily_inventory
    GROUP BY property_id
),
bk AS (
    SELECT
        b.property_id,
        SUM(CASE WHEN b.status = 'confirmed' THEN b.room_nights ELSE 0 END) AS sold_room_nights,
        SUM(CASE WHEN b.status = 'confirmed' THEN b.gross_revenue_usd ELSE 0.0 END) AS gross_revenue_usd,
        SUM(CASE WHEN b.status = 'confirmed' THEN b.commission_usd ELSE 0.0 END) AS total_commission_usd,
        SUM(CASE WHEN b.status = 'confirmed' AND c.channel_type = 'ota' THEN b.commission_usd ELSE 0.0 END) AS ota_commission_leak_usd,
        SUM(CASE WHEN b.status = 'confirmed' THEN b.payment_fee_usd ELSE 0.0 END) AS payment_fee_usd,
        SUM(CASE WHEN b.status = 'confirmed' THEN b.net_revenue_usd ELSE 0.0 END) AS net_revenue_usd,
        SUM(CASE WHEN b.status = 'confirmed' AND c.channel_type = 'ota' THEN b.room_nights ELSE 0 END) AS ota_room_nights,
        SUM(CASE WHEN b.status = 'confirmed' AND c.channel_type = 'direct' THEN b.room_nights ELSE 0 END) AS direct_room_nights,
        SUM(CASE WHEN b.status = 'cancelled' THEN b.gross_revenue_usd ELSE 0.0 END) AS cancelled_revenue_drag_usd
    FROM bookings b
    JOIN channels c ON b.channel_id = c.channel_id
    GROUP BY b.property_id
),
parity AS (
    SELECT
        property_id,
        COUNT(*) AS rate_shop_checks,
        SUM(is_parity_violation) AS parity_violations,
        ROUND(AVG(CASE WHEN is_parity_violation = 1 THEN undercut_usd END), 2) AS avg_undercut_usd
    FROM rate_shop_snapshots
    GROUP BY property_id
)
SELECT
    p.property_id,
    p.name AS property_name,
    p.city,
    p.tier,
    p.total_rooms,
    inv.available_room_nights,
    COALESCE(bk.sold_room_nights, 0) AS sold_room_nights,
    ROUND(100.0 * COALESCE(bk.sold_room_nights, 0) / NULLIF(inv.available_room_nights, 0), 2) AS occupancy_pct,
    ROUND(COALESCE(bk.gross_revenue_usd, 0.0) / NULLIF(bk.sold_room_nights, 0), 2) AS gross_adr_usd,
    ROUND(COALESCE(bk.net_revenue_usd, 0.0) / NULLIF(bk.sold_room_nights, 0), 2) AS net_adr_usd,
    ROUND(COALESCE(bk.gross_revenue_usd, 0.0) / NULLIF(inv.available_room_nights, 0), 2) AS gross_revpar_usd,
    ROUND(COALESCE(bk.net_revenue_usd, 0.0) / NULLIF(inv.available_room_nights, 0), 2) AS net_revpar_usd,
    ROUND(COALESCE(bk.gross_revenue_usd, 0.0), 2) AS gross_revenue_usd,
    ROUND(COALESCE(bk.net_revenue_usd, 0.0), 2) AS net_revenue_usd,
    ROUND(COALESCE(bk.ota_commission_leak_usd, 0.0), 2) AS ota_commission_leak_usd,
    ROUND(100.0 * COALESCE(bk.ota_room_nights, 0) / NULLIF(bk.sold_room_nights, 0), 2) AS ota_share_pct,
    ROUND(100.0 * COALESCE(bk.direct_room_nights, 0) / NULLIF(bk.sold_room_nights, 0), 2) AS direct_share_pct,
    ROUND(COALESCE(bk.cancelled_revenue_drag_usd, 0.0), 2) AS cancelled_revenue_drag_usd,
    ROUND(100.0 * COALESCE(parity.parity_violations, 0) / NULLIF(parity.rate_shop_checks, 0), 2) AS parity_violation_rate_pct,
    COALESCE(parity.avg_undercut_usd, 0.0) AS avg_undercut_usd
FROM properties p
JOIN inv ON p.property_id = inv.property_id
LEFT JOIN bk ON p.property_id = bk.property_id
LEFT JOIN parity ON p.property_id = parity.property_id;
"""


def get_connection(db_path: Path = DEFAULT_DB_PATH, read_only: bool = False) -> sqlite3.Connection:
    if read_only:
        if not db_path.exists():
            raise FileNotFoundError(f"SQLite database not found: {db_path}")
        conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
        conn.execute("PRAGMA query_only = ON;")
    else:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.row_factory = sqlite3.Row
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    conn.executemany(
        """
        INSERT OR IGNORE INTO channels
            (channel_id, channel_name, channel_type, commission_rate, payment_fee_rate)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            (c.channel_id, c.channel_name, c.channel_type, c.commission_rate, c.payment_fee_rate)
            for c in DEFAULT_CHANNELS
        ],
    )
    conn.commit()


def get_schema_ddl(conn: sqlite3.Connection) -> str:
    rows = conn.execute(
        """
        SELECT sql FROM sqlite_master
        WHERE type IN ('table', 'view')
          AND name NOT LIKE 'sqlite_%'
          AND sql IS NOT NULL
        ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END, name
        """
    ).fetchall()
    return "\n\n".join(r["sql"] for r in rows)
