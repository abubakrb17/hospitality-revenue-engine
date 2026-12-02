from __future__ import annotations
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_DB_PATH = DATA_DIR / "hospitality.db"
EVAL_RESULTS_DIR = PROJECT_ROOT / "evals" / "results"

LLM_MODEL_ID = "gemini-3.5-flash-lite"
ChannelType = Literal["direct", "ota", "corporate"]


class ChannelContract(BaseModel):
    """Canonical booking channel fee & commission schedule."""

    model_config = ConfigDict(extra="forbid")

    channel_id: str
    channel_name: str
    channel_type: ChannelType
    commission_rate: float = Field(ge=0.0, le=0.40)
    payment_fee_rate: float = Field(ge=0.0, le=0.10)

    @property
    def total_take_rate(self) -> float:
        return round(self.commission_rate + self.payment_fee_rate, 4)


DEFAULT_CHANNELS: tuple[ChannelContract, ...] = (
    ChannelContract(
        channel_id="direct_web",
        channel_name="Direct Website",
        channel_type="direct",
        commission_rate=0.00,
        payment_fee_rate=0.022,
    ),
    ChannelContract(
        channel_id="direct_phone",
        channel_name="Direct Phone / Walk-In",
        channel_type="direct",
        commission_rate=0.00,
        payment_fee_rate=0.018,
    ),
    ChannelContract(
        channel_id="booking_com",
        channel_name="Booking.com",
        channel_type="ota",
        commission_rate=0.17,
        payment_fee_rate=0.015,
    ),
    ChannelContract(
        channel_id="expedia",
        channel_name="Expedia",
        channel_type="ota",
        commission_rate=0.20,
        payment_fee_rate=0.015,
    ),
    ChannelContract(
        channel_id="agoda",
        channel_name="Agoda",
        channel_type="ota",
        commission_rate=0.19,
        payment_fee_rate=0.015,
    ),
    ChannelContract(
        channel_id="corporate_gds",
        channel_name="Corporate / GDS",
        channel_type="corporate",
        commission_rate=0.10,
        payment_fee_rate=0.020,
    ),
)


class GuardrailPolicy(BaseModel):
    """Deterministic business & SQL safety limits."""

    model_config = ConfigDict(extra="forbid")

    max_sql_rows: int = Field(default=200, ge=1, le=2000)
    max_sql_retries: int = Field(default=2, ge=0, le=5)
    numeric_tolerance_rel: float = Field(default=0.01, ge=0.0, le=0.05)
    min_direct_margin_buffer: float = Field(default=0.03, ge=0.0, le=0.15)
    parity_violation_threshold_usd: float = Field(default=1.00, ge=0.0)
