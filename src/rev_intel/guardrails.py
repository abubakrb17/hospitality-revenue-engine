from __future__ import annotations
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from rev_intel.config import GuardrailPolicy

YieldDecision = Literal["APPROVED", "APPROVED_WITH_WARNINGS", "REJECTED"]
ViolationSeverity = Literal["HARD_BLOCK", "SOFT_WARN"]

MAX_REALISTIC_SHIFT_SHARE = 0.60
HIGH_PROMO_WARN_RATE = 0.12
PARITY_FIRST_WARN_PCT = 30.0


class YieldViolation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    severity: ViolationSeverity
    message: str


class ChannelGuardrailVerdict(BaseModel):
    """Deterministic unit-economics margin-floor verdict for shifting one OTA channel direct."""

    model_config = ConfigDict(extra="forbid")

    channel_id: str
    channel_name: str
    ota_take_rate: float = Field(ge=0.0, le=1.0)
    direct_fee_rate: float = Field(ge=0.0, le=1.0)
    direct_marketing_cost_rate: float = Field(ge=0.0, le=1.0)
    proposed_discount_rate: float = Field(ge=0.0, le=1.0)
    breakeven_discount_rate: float = Field(ge=0.0, le=1.0)
    max_safe_discount_rate: float = Field(ge=0.0, le=1.0)
    unit_margin_lift_rate: float
    decision: YieldDecision
    approved: bool
    hard_blocks: list[YieldViolation]
    soft_warnings: list[YieldViolation]


def compute_discount_bounds(
    ota_take_rate: float,
    direct_fee_rate: float,
    direct_marketing_cost_rate: float,
    min_margin_buffer: float,
) -> tuple[float, float]:
    """Return exact (breakeven_discount_rate, max_safe_discount_rate) for an OTA->Direct shift."""
    denom = 1.0 - direct_fee_rate - direct_marketing_cost_rate
    if denom <= 0.0:
        return 0.0, 0.0
    breakeven = max(0.0, 1.0 - (1.0 - ota_take_rate) / denom)
    max_safe = max(0.0, 1.0 - (1.0 - ota_take_rate + min_margin_buffer) / denom)
    return round(breakeven, 4), round(max_safe, 4)


def evaluate_channel_shift_guardrails(
    channel_id: str,
    channel_name: str,
    ota_take_rate: float,
    direct_fee_rate: float,
    direct_marketing_cost_rate: float,
    proposed_discount_rate: float,
    shift_share: float,
    policy: GuardrailPolicy | None = None,
) -> ChannelGuardrailVerdict:
    """Enforce deterministic unit-economics margin floors on a proposed OTA-to-Direct shift."""
    pol = policy or GuardrailPolicy()
    denom = 1.0 - direct_fee_rate - direct_marketing_cost_rate
    breakeven, max_safe = compute_discount_bounds(
        ota_take_rate=ota_take_rate,
        direct_fee_rate=direct_fee_rate,
        direct_marketing_cost_rate=direct_marketing_cost_rate,
        min_margin_buffer=pol.min_direct_margin_buffer,
    )
    unit_lift = (1.0 - proposed_discount_rate) * denom - (1.0 - ota_take_rate)

    hard_blocks: list[YieldViolation] = []
    soft_warnings: list[YieldViolation] = []

    if shift_share <= 0.0 or shift_share > MAX_REALISTIC_SHIFT_SHARE:
        hard_blocks.append(
            YieldViolation(
                code="UNREALISTIC_SHIFT_SHARE",
                severity="HARD_BLOCK",
                message=(
                    f"Shift share {shift_share:.1%} is outside realistic bounds "
                    f"(0%, {MAX_REALISTIC_SHIFT_SHARE:.0%}]."
                ),
            )
        )

    if denom <= 0.0:
        hard_blocks.append(
            YieldViolation(
                code="DIRECT_COST_EXCEEDS_REVENUE",
                severity="HARD_BLOCK",
                message="Direct payment fee + marketing cost rate meets or exceeds 100%.",
            )
        )

    if unit_lift <= 0.0:
        hard_blocks.append(
            YieldViolation(
                code="NEGATIVE_UNIT_LIFT",
                severity="HARD_BLOCK",
                message=(
                    f"Proposed {proposed_discount_rate:.1%} promo yields {unit_lift:+.2%} unit margin lift "
                    f"on {channel_name} (exceeds {breakeven:.2%} break-even cap)."
                ),
            )
        )
    elif unit_lift < pol.min_direct_margin_buffer - 1e-9:
        hard_blocks.append(
            YieldViolation(
                code="MARGIN_BUFFER_BREACHED",
                severity="HARD_BLOCK",
                message=(
                    f"Proposed {proposed_discount_rate:.1%} promo leaves {unit_lift:+.2%} unit lift, "
                    f"below required {pol.min_direct_margin_buffer:.1%} floor (max safe promo: {max_safe:.2%})."
                ),
            )
        )

    if not hard_blocks and proposed_discount_rate > HIGH_PROMO_WARN_RATE:
        soft_warnings.append(
            YieldViolation(
                code="HIGH_PROMO_DILUTION_RISK",
                severity="SOFT_WARN",
                message=(
                    f"Direct promo {proposed_discount_rate:.1%} exceeds {HIGH_PROMO_WARN_RATE:.0%} "
                    "brand-rate guideline; keep strictly member-fenced."
                ),
            )
        )

    if hard_blocks:
        decision: YieldDecision = "REJECTED"
    elif soft_warnings:
        decision = "APPROVED_WITH_WARNINGS"
    else:
        decision = "APPROVED"

    return ChannelGuardrailVerdict(
        channel_id=channel_id,
        channel_name=channel_name,
        ota_take_rate=round(ota_take_rate, 4),
        direct_fee_rate=round(direct_fee_rate, 4),
        direct_marketing_cost_rate=round(direct_marketing_cost_rate, 4),
        proposed_discount_rate=round(proposed_discount_rate, 4),
        breakeven_discount_rate=breakeven,
        max_safe_discount_rate=max_safe,
        unit_margin_lift_rate=round(unit_lift, 4),
        decision=decision,
        approved=(decision != "REJECTED"),
        hard_blocks=hard_blocks,
        soft_warnings=soft_warnings,
    )
