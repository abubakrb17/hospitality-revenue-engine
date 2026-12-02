from __future__ import annotations
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
import numpy as np
from rev_intel.config import DEFAULT_CHANNELS, DEFAULT_DB_PATH, GuardrailPolicy
from rev_intel.db import get_connection, init_schema


@dataclass(frozen=True)
class PropertyBlueprint:
    property_id: str
    name: str
    city: str
    tier: str
    total_rooms: int
    star_rating: float
    base_bar_usd: float
    base_occupancy: float
    # Weights for: [direct_web, direct_phone, booking_com, expedia, agoda, corporate_gds]
    channel_weights: tuple[float, float, float, float, float, float]
    parity_leak_prob: float


PORTFOLIO_BLUEPRINTS: tuple[PropertyBlueprint, ...] = (
    # High-leakage OTA hotspots (heavy Expedia/Booking.com + frequent rate parity undercuts)
    PropertyBlueprint("PROP-01", "Azure Bay Resort", "Limassol", "Resort", 140, 4.7, 245.0, 0.78, (0.14, 0.05, 0.34, 0.28, 0.14, 0.05), 0.44),
    PropertyBlueprint("PROP-02", "Solstice Beach Club", "Palma", "Resort", 120, 4.6, 260.0, 0.76, (0.16, 0.05, 0.33, 0.25, 0.16, 0.05), 0.40),
    PropertyBlueprint("PROP-03", "Harborlight Grand", "Barcelona", "Urban", 110, 4.5, 220.0, 0.80, (0.18, 0.06, 0.32, 0.24, 0.11, 0.09), 0.35),
    # Balanced mid-leakage properties
    PropertyBlueprint("PROP-04", "Aegean Cliff Suites", "Athens", "Resort", 95, 4.6, 210.0, 0.73, (0.26, 0.08, 0.28, 0.18, 0.12, 0.08), 0.16),
    PropertyBlueprint("PROP-05", "Riviera Promenade Hotel", "Nice", "Urban", 100, 4.4, 230.0, 0.75, (0.27, 0.08, 0.27, 0.17, 0.09, 0.12), 0.15),
    PropertyBlueprint("PROP-06", "Dalmatian Coast Resort", "Dubrovnik", "Resort", 90, 4.5, 225.0, 0.74, (0.25, 0.07, 0.30, 0.18, 0.13, 0.07), 0.18),
    PropertyBlueprint("PROP-07", "Tagus Business Tower", "Lisbon", "Urban", 130, 4.3, 185.0, 0.77, (0.24, 0.07, 0.24, 0.14, 0.06, 0.25), 0.12),
    PropertyBlueprint("PROP-08", "Navigli Central Hotel", "Milan", "Urban", 105, 4.4, 205.0, 0.76, (0.25, 0.07, 0.23, 0.14, 0.06, 0.25), 0.11),
    PropertyBlueprint("PROP-09", "Old Quarter House", "Prague", "Boutique", 65, 4.5, 165.0, 0.71, (0.30, 0.09, 0.26, 0.15, 0.10, 0.10), 0.14),
    # Direct-strong benchmarks (low OTA dependence, tight rate parity)
    PropertyBlueprint("PROP-10", "Olive Grove Sanctuary", "Kyrenia", "Boutique", 55, 4.8, 195.0, 0.74, (0.46, 0.14, 0.19, 0.09, 0.05, 0.07), 0.05),
    PropertyBlueprint("PROP-11", "Vinho Heritage Boutique", "Porto", "Boutique", 60, 4.7, 175.0, 0.72, (0.44, 0.13, 0.20, 0.10, 0.05, 0.08), 0.06),
    PropertyBlueprint("PROP-12", "Alameda Courtyard", "Valencia", "Boutique", 70, 4.6, 170.0, 0.73, (0.42, 0.12, 0.21, 0.10, 0.06, 0.09), 0.06),
)

CHANNEL_IDS = [c.channel_id for c in DEFAULT_CHANNELS]
CHANNEL_BY_ID = {c.channel_id: c for c in DEFAULT_CHANNELS}
OTA_CHANNEL_IDS = [c.channel_id for c in DEFAULT_CHANNELS if c.channel_type == "ota"]

CANCEL_PROBS = {
    "direct_web": 0.07,
    "direct_phone": 0.05,
    "booking_com": 0.21,
    "expedia": 0.23,
    "agoda": 0.24,
    "corporate_gds": 0.08,
}
NOSHOW_PROBS = {
    "direct_web": 0.01,
    "direct_phone": 0.01,
    "booking_com": 0.025,
    "expedia": 0.025,
    "agoda": 0.03,
    "corporate_gds": 0.01,
}


def _season_info(d: date) -> tuple[str, float, float]:
    if d.month in (6, 7, 8):
        return "Peak", 1.24, 1.10
    if d.month in (5, 9):
        return "Shoulder", 1.06, 1.00
    return "Low", 0.88, 0.86


def build_portfolio_db(
    db_path: Path = DEFAULT_DB_PATH,
    start_date: date = date(2026, 4, 1),
    days: int = 180,
    seed: int = 42,
    overwrite: bool = True,
) -> dict[str, int]:
    if overwrite and db_path.exists():
        db_path.unlink()

    rng = np.random.default_rng(seed)
    policy = GuardrailPolicy()
    conn = get_connection(db_path, read_only=False)
    init_schema(conn)

    stay_dates = [start_date + timedelta(days=i) for i in range(days)]

    prop_rows = [
        (p.property_id, p.name, p.city, p.tier, p.total_rooms, p.star_rating)
        for p in PORTFOLIO_BLUEPRINTS
    ]
    conn.executemany(
        "INSERT INTO properties (property_id, name, city, tier, total_rooms, star_rating) VALUES (?, ?, ?, ?, ?, ?)",
        prop_rows,
    )

    inventory_rows: list[tuple] = []
    parity_rows: list[tuple] = []
    booking_rows: list[tuple] = []
    booking_counter = 1

    for prop in PORTFOLIO_BLUEPRINTS:
        remaining = np.full(days, prop.total_rooms, dtype=int)
        daily_bars = np.zeros(days, dtype=float)
        daily_target_occ = np.zeros(days, dtype=float)
        ota_undercut_lookup: dict[tuple[str, int], float] = {}

        # 1. Generate daily inventory & OTA rate-shop snapshots
        for d_idx, d in enumerate(stay_dates):
            season, rate_mult, occ_mult = _season_info(d)
            is_weekend = d.weekday() in (4, 5)
            wknd_mult = 1.14 if (is_weekend and prop.tier in ("Resort", "Boutique")) else (0.95 if is_weekend else 1.05)
            bar = round(prop.base_bar_usd * rate_mult * wknd_mult * float(rng.uniform(0.95, 1.05)), 2)
            daily_bars[d_idx] = bar
            daily_target_occ[d_idx] = float(np.clip(prop.base_occupancy * occ_mult * rng.uniform(0.90, 1.06), 0.35, 0.94))
            inventory_rows.append((prop.property_id, d.isoformat(), prop.total_rooms, bar, season))

            for ota_id in OTA_CHANNEL_IDS:
                chan_boost = 1.25 if ota_id == "agoda" else (1.10 if ota_id == "expedia" else 0.85)
                if rng.random() < min(0.85, prop.parity_leak_prob * chan_boost):
                    undercut = round(float(rng.uniform(6.0, 26.0)), 2)
                    ota_rate = round(max(45.0, bar - undercut), 2)
                else:
                    delta = round(float(rng.uniform(-0.40, 4.00)), 2)
                    ota_rate = round(bar + delta, 2)
                actual_undercut = round(bar - ota_rate, 2)
                is_viol = 1 if actual_undercut >= policy.parity_violation_threshold_usd else 0
                ota_undercut_lookup[(ota_id, d_idx)] = max(0.0, actual_undercut)
                parity_rows.append((
                    prop.property_id,
                    ota_id,
                    d.isoformat(),
                    bar,
                    ota_rate,
                    actual_undercut,
                    is_viol,
                ))

        # 2. Generate reservations respecting daily room capacity (zero overbooking)
        weights = np.asarray(prop.channel_weights, dtype=float)
        weights /= weights.sum()

        for d_idx, d in enumerate(stay_dates):
            target_remaining = int(round(prop.total_rooms * (1.0 - daily_target_occ[d_idx])))
            attempts = 0
            while remaining[d_idx] > target_remaining and attempts < prop.total_rooms * 3:
                attempts += 1
                ch_id = CHANNEL_IDS[int(rng.choice(len(CHANNEL_IDS), p=weights))]
                ch = CHANNEL_BY_ID[ch_id]

                max_nights = min(5 if prop.tier == "Resort" else 4, days - d_idx)
                nights = int(rng.integers(1, max_nights + 1))
                rooms = 2 if (remaining[d_idx] >= 2 and rng.random() < 0.14) else 1

                # Ensure capacity exists across all nights of stay before confirming
                if int(remaining[d_idx : d_idx + nights].min()) < rooms:
                    nights = 1
                    rooms = 1
                    if remaining[d_idx] < 1:
                        break

                # Status draw
                u = float(rng.random())
                if u < CANCEL_PROBS[ch_id]:
                    status = "cancelled"
                elif u < CANCEL_PROBS[ch_id] + NOSHOW_PROBS[ch_id]:
                    status = "no_show"
                else:
                    status = "confirmed"
                    remaining[d_idx : d_idx + nights] -= rooms

                # Pricing aligned with BAR, corporate discount, or observed OTA parity undercut
                avg_bar = float(daily_bars[d_idx : d_idx + nights].mean())
                if ch_id == "corporate_gds":
                    gross_adr = round(avg_bar * float(rng.uniform(0.88, 0.94)), 2)
                elif ch.channel_type == "ota":
                    leak = ota_undercut_lookup.get((ch_id, d_idx), 0.0)
                    gross_adr = round(max(45.0, avg_bar - leak * float(rng.uniform(0.6, 1.0))), 2)
                else:
                    gross_adr = round(avg_bar * float(rng.uniform(0.97, 1.03)), 2)

                room_nights = nights * rooms
                gross_rev = round(gross_adr * room_nights, 2)
                comm_usd = round(gross_rev * ch.commission_rate, 2)
                pay_fee_usd = round(gross_rev * ch.payment_fee_rate, 2)
                net_rev = round(gross_rev - comm_usd - pay_fee_usd, 2)

                lead_days = int(
                    rng.integers(14, 95) if ch.channel_type == "ota" else (
                        rng.integers(1, 25) if ch_id == "corporate_gds" else rng.integers(0, 45)
                    )
                )
                booked_at = (d - timedelta(days=lead_days)).isoformat()

                booking_rows.append((
                    f"BK-{booking_counter:06d}",
                    prop.property_id,
                    ch_id,
                    booked_at,
                    d.isoformat(),
                    nights,
                    rooms,
                    room_nights,
                    gross_adr,
                    gross_rev,
                    comm_usd,
                    pay_fee_usd,
                    net_rev,
                    status,
                    lead_days,
                ))
                booking_counter += 1

    conn.executemany(
        "INSERT INTO daily_inventory (property_id, stay_date, available_rooms, bar_direct_usd, season_band) VALUES (?, ?, ?, ?, ?)",
        inventory_rows,
    )
    conn.executemany(
        """
        INSERT INTO rate_shop_snapshots
            (property_id, channel_id, stay_date, direct_rate_usd, ota_rate_usd, undercut_usd, is_parity_violation)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        parity_rows,
    )
    conn.executemany(
        """
        INSERT INTO bookings (
            booking_id, property_id, channel_id, booked_at, check_in, nights, rooms_booked,
            room_nights, gross_adr_usd, gross_revenue_usd, commission_usd, payment_fee_usd,
            net_revenue_usd, status, lead_time_days
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        booking_rows,
    )
    conn.commit()
    conn.close()

    return {
        "properties": len(prop_rows),
        "daily_inventory": len(inventory_rows),
        "rate_shop_snapshots": len(parity_rows),
        "bookings": len(booking_rows),
    }
