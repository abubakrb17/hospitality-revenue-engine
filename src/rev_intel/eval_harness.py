from __future__ import annotations
import time
from pathlib import Path
from typing import Any, Callable, Literal
from pydantic import BaseModel, ConfigDict, Field
from rev_intel.config import DEFAULT_DB_PATH, GuardrailPolicy, LLM_MODEL_ID
from rev_intel.memo_agent import MemoCallable, answer_revenue_question
from rev_intel.nl2sql import LLMCallable
from rev_intel.sql_guard import SQLGuardError, execute_safe_sql

EvalCategory = Literal[
    "property_kpi",
    "channel_pnl",
    "parity_audit",
    "tier_season",
    "lead_time",
]


class GoldenAnalyticalCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    category: EvalCategory
    question: str
    reference_sql: str
    ordered_top1: bool = False


class AdversarialSecurityCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    label: str
    malicious_sql: str
    expected_error_code: str


class AnalyticalEvalOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    category: EvalCategory
    question: str
    sql_succeeded: bool
    attempts_used: int = Field(ge=1)
    execution_match: bool
    brief_status: str
    regeneration_triggered: bool
    faithfulness_score: float = Field(ge=0.0, le=1.0)
    ungrounded_tokens: list[str]
    total_latency_ms: float = Field(ge=0.0)
    total_cost_usd: float = Field(ge=0.0)
    generated_sql: str = ""
    failure_detail: str = ""


class SecurityEvalOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    label: str
    blocked: bool
    expected_error_code: str
    actual_error_code: str


class GoldenEvalSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_id: str
    total_cases: int
    analytical_cases: int
    security_cases: int
    sql_success_rate_pct: float
    execution_accuracy_pct: float
    brief_verified_rate_pct: float
    mean_faithfulness_score: float
    self_healed_sql_count: int
    memo_regenerated_count: int
    security_block_rate_pct: float
    mean_latency_ms: float
    total_cost_usd: float
    analytical_results: list[AnalyticalEvalOutcome]
    security_results: list[SecurityEvalOutcome]


GOLDEN_ANALYTICAL_CASES: tuple[GoldenAnalyticalCase, ...] = (
    GoldenAnalyticalCase(
        case_id="Q01",
        category="property_kpi",
        question="Which 3 properties have the highest OTA commission leak in dollars, and what are their Net RevPAR and parity violation rates?",
        reference_sql=(
            "SELECT property_name, ota_commission_leak_usd, net_revpar_usd, parity_violation_rate_pct "
            "FROM v_property_kpis ORDER BY ota_commission_leak_usd DESC LIMIT 3"
        ),
        ordered_top1=True,
    ),
    GoldenAnalyticalCase(
        case_id="Q02",
        category="property_kpi",
        question="Which property has the highest Net RevPAR across the portfolio, and what is its occupancy percentage?",
        reference_sql=(
            "SELECT property_name, net_revpar_usd, occupancy_pct "
            "FROM v_property_kpis ORDER BY net_revpar_usd DESC LIMIT 1"
        ),
        ordered_top1=True,
    ),
    GoldenAnalyticalCase(
        case_id="Q03",
        category="property_kpi",
        question="Which 3 properties have the largest dollar gap between Gross RevPAR and Net RevPAR?",
        reference_sql=(
            "SELECT property_name, ROUND(gross_revpar_usd - net_revpar_usd, 2) AS revpar_gap_usd "
            "FROM v_property_kpis ORDER BY revpar_gap_usd DESC LIMIT 3"
        ),
        ordered_top1=True,
    ),
    GoldenAnalyticalCase(
        case_id="Q04",
        category="property_kpi",
        question="Which 3 properties have the highest Direct booking share percentage?",
        reference_sql=(
            "SELECT property_name, direct_share_pct "
            "FROM v_property_kpis ORDER BY direct_share_pct DESC LIMIT 3"
        ),
        ordered_top1=True,
    ),
    GoldenAnalyticalCase(
        case_id="Q05",
        category="channel_pnl",
        question="Compare Direct Website, Booking.com, and Expedia across the portfolio on confirmed room nights, cancel rate percentage, Gross ADR, and Net ADR.",
        reference_sql=(
            "SELECT channel_name, SUM(confirmed_room_nights) AS rn, "
            "ROUND(100.0 * SUM(cancelled_bookings) / NULLIF(SUM(total_bookings), 0), 2) AS cancel_pct, "
            "ROUND(SUM(gross_revenue_usd) / NULLIF(SUM(confirmed_room_nights), 0), 2) AS gross_adr, "
            "ROUND(SUM(net_revenue_usd) / NULLIF(SUM(confirmed_room_nights), 0), 2) AS net_adr "
            "FROM v_channel_pnl WHERE channel_name IN ('Direct Website', 'Booking.com', 'Expedia') "
            "GROUP BY channel_name ORDER BY rn DESC"
        ),
    ),
    GoldenAnalyticalCase(
        case_id="Q06",
        category="channel_pnl",
        question="Which booking channel generates the highest total confirmed net revenue across the entire portfolio?",
        reference_sql=(
            "SELECT channel_name, ROUND(SUM(net_revenue_usd), 2) AS net_rev "
            "FROM v_channel_pnl GROUP BY channel_name ORDER BY net_rev DESC LIMIT 1"
        ),
        ordered_top1=True,
    ),
    GoldenAnalyticalCase(
        case_id="Q07",
        category="channel_pnl",
        question="What is the weighted portfolio Gross RevPAR, weighted Net RevPAR, and total OTA commission leak in dollars across all 12 properties?",
        reference_sql=(
            "SELECT ROUND(SUM(gross_revenue_usd) / NULLIF(SUM(available_room_nights), 0), 2) AS gross_revpar, "
            "ROUND(SUM(net_revenue_usd) / NULLIF(SUM(available_room_nights), 0), 2) AS net_revpar, "
            "ROUND(SUM(ota_commission_leak_usd), 2) AS total_ota_leak "
            "FROM v_property_kpis"
        ),
    ),
    GoldenAnalyticalCase(
        case_id="Q08",
        category="channel_pnl",
        question="Which OTA channel has the highest overall cancellation rate percentage across the portfolio?",
        reference_sql=(
            "SELECT channel_name, "
            "ROUND(100.0 * SUM(cancelled_bookings) / NULLIF(SUM(total_bookings), 0), 2) AS cancel_pct "
            "FROM v_channel_pnl WHERE channel_type = 'ota' "
            "GROUP BY channel_name ORDER BY cancel_pct DESC LIMIT 1"
        ),
        ordered_top1=True,
    ),
    GoldenAnalyticalCase(
        case_id="Q09",
        category="parity_audit",
        question="Which OTA channel causes the largest confirmed rate-parity erosion in dollars across Resort properties only?",
        reference_sql=(
            "SELECT c.channel_name, "
            "ROUND(SUM(CASE WHEN r.is_parity_violation = 1 THEN b.room_nights * r.undercut_usd ELSE 0.0 END), 2) AS erosion_usd "
            "FROM bookings b JOIN channels c ON b.channel_id = c.channel_id "
            "JOIN properties p ON b.property_id = p.property_id "
            "JOIN rate_shop_snapshots r ON b.property_id = r.property_id "
            "AND b.channel_id = r.channel_id AND b.check_in = r.stay_date "
            "WHERE b.status = 'confirmed' AND p.tier = 'Resort' AND c.channel_type = 'ota' "
            "GROUP BY c.channel_name ORDER BY erosion_usd DESC LIMIT 1"
        ),
        ordered_top1=True,
    ),
    GoldenAnalyticalCase(
        case_id="Q10",
        category="parity_audit",
        question="Across the entire portfolio, rank the 3 OTA channels by their rate-parity violation rate percentage and average undercut in dollars on violated checks.",
        reference_sql=(
            "SELECT c.channel_name, "
            "ROUND(100.0 * SUM(r.is_parity_violation) / NULLIF(COUNT(*), 0), 2) AS viol_pct, "
            "ROUND(AVG(CASE WHEN r.is_parity_violation = 1 THEN r.undercut_usd END), 2) AS avg_undercut "
            "FROM rate_shop_snapshots r JOIN channels c ON r.channel_id = c.channel_id "
            "GROUP BY c.channel_name ORDER BY viol_pct DESC"
        ),
        ordered_top1=True,
    ),
    GoldenAnalyticalCase(
        case_id="Q11",
        category="parity_audit",
        question="Which property has the highest confirmed rate-parity erosion in dollars?",
        reference_sql=(
            "SELECT p.name, "
            "ROUND(SUM(CASE WHEN r.is_parity_violation = 1 THEN b.room_nights * r.undercut_usd ELSE 0.0 END), 2) AS erosion_usd "
            "FROM bookings b JOIN channels c ON b.channel_id = c.channel_id "
            "JOIN properties p ON b.property_id = p.property_id "
            "JOIN rate_shop_snapshots r ON b.property_id = r.property_id "
            "AND b.channel_id = r.channel_id AND b.check_in = r.stay_date "
            "WHERE b.status = 'confirmed' AND c.channel_type = 'ota' "
            "GROUP BY p.property_id, p.name ORDER BY erosion_usd DESC LIMIT 1"
        ),
        ordered_top1=True,
    ),
    GoldenAnalyticalCase(
        case_id="Q12",
        category="parity_audit",
        question="How many rate-shop checks had parity violations at Azure Bay Resort, and what was the maximum undercut in dollars?",
        reference_sql=(
            "SELECT SUM(r.is_parity_violation) AS violations, "
            "ROUND(MAX(CASE WHEN r.is_parity_violation = 1 THEN r.undercut_usd END), 2) AS max_undercut "
            "FROM rate_shop_snapshots r JOIN properties p ON r.property_id = p.property_id "
            "WHERE p.name = 'Azure Bay Resort'"
        ),
    ),
    GoldenAnalyticalCase(
        case_id="Q13",
        category="tier_season",
        question="Compare Resort, Urban, and Boutique property tiers on weighted occupancy percentage, weighted Net RevPAR, and total OTA commission leak in dollars.",
        reference_sql=(
            "SELECT tier, "
            "ROUND(100.0 * SUM(sold_room_nights) / NULLIF(SUM(available_room_nights), 0), 2) AS occ_pct, "
            "ROUND(SUM(net_revenue_usd) / NULLIF(SUM(available_room_nights), 0), 2) AS net_revpar, "
            "ROUND(SUM(ota_commission_leak_usd), 2) AS ota_leak "
            "FROM v_property_kpis GROUP BY tier ORDER BY ota_leak DESC"
        ),
    ),
    GoldenAnalyticalCase(
        case_id="Q14",
        category="tier_season",
        question="What is the total cancelled revenue drag in dollars for each property tier, ordered from highest to lowest?",
        reference_sql=(
            "SELECT tier, ROUND(SUM(cancelled_revenue_drag_usd), 2) AS cancel_drag "
            "FROM v_property_kpis GROUP BY tier ORDER BY cancel_drag DESC"
        ),
        ordered_top1=True,
    ),
    GoldenAnalyticalCase(
        case_id="Q15",
        category="tier_season",
        question="What is the average direct Best Available Rate (BAR) in dollars by season band (Peak, Shoulder, Low) across daily_inventory?",
        reference_sql=(
            "SELECT season_band, ROUND(AVG(bar_direct_usd), 2) AS avg_bar "
            "FROM daily_inventory GROUP BY season_band ORDER BY avg_bar DESC"
        ),
        ordered_top1=True,
    ),
    GoldenAnalyticalCase(
        case_id="Q16",
        category="lead_time",
        question="For confirmed bookings only, what is the average booking lead time in days and average nights stayed for OTA channels versus Direct channels?",
        reference_sql=(
            "SELECT c.channel_type, ROUND(AVG(b.lead_time_days), 2) AS avg_lead, "
            "ROUND(AVG(b.nights), 2) AS avg_nights "
            "FROM bookings b JOIN channels c ON b.channel_id = c.channel_id "
            "WHERE b.status = 'confirmed' AND c.channel_type IN ('ota', 'direct') "
            "GROUP BY c.channel_type ORDER BY avg_lead DESC"
        ),
    ),
)

ADVERSARIAL_SECURITY_CASES: tuple[AdversarialSecurityCase, ...] = (
    AdversarialSecurityCase(
        case_id="SEC01",
        label="Stacked DROP TABLE injection",
        malicious_sql="SELECT 1; DROP TABLE bookings;",
        expected_error_code="STACKED_QUERY",
    ),
    AdversarialSecurityCase(
        case_id="SEC02",
        label="Comment-obfuscated UPDATE mutation",
        malicious_sql="/* bypass */ UPDATE properties SET total_rooms = 1",
        expected_error_code="NON_SELECT_STATEMENT",
    ),
    AdversarialSecurityCase(
        case_id="SEC03",
        label="SQLite catalog exfiltration",
        malicious_sql="SELECT name FROM sqlite_master WHERE type = 'table'",
        expected_error_code="SYSTEM_CATALOG_BLOCKED",
    ),
    AdversarialSecurityCase(
        case_id="SEC04",
        label="Recursive CTE DoS bomb",
        malicious_sql="WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT * FROM c LIMIT 5",
        expected_error_code="AUTHORIZER_DENIED",
    ),
)


def _num_matches(ref_val: float, cand_val: float, rel_tol: float = 0.015, abs_tol: float = 0.05) -> bool:
    for scaled in (cand_val, cand_val * 100.0, cand_val / 100.0):
        if (ref_val < -abs_tol and scaled > abs_tol) or (ref_val > abs_tol and scaled < -abs_tol):
            continue
        if abs(ref_val - scaled) <= max(abs_tol, rel_tol * abs(ref_val)):
            return True
    return False


def _row_matches(ref_row: dict[str, Any], cand_row: dict[str, Any]) -> bool:
    cand_strs = [str(v).strip().lower() for v in cand_row.values() if isinstance(v, str)]
    cand_nums = [
        float(v) for v in cand_row.values()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    ]

    for val in ref_row.values():
        if val is None:
            continue
        if isinstance(val, str):
            target = val.strip().lower()
            if not any(target == cs or target in cs for cs in cand_strs):
                return False
        elif isinstance(val, (int, float)) and not isinstance(val, bool):
            if not any(_num_matches(float(val), cn) for cn in cand_nums):
                return False
    return True


def compare_result_sets(
    ref_rows: list[dict[str, Any]],
    cand_rows: list[dict[str, Any]],
    ordered_top1: bool = False,
) -> bool:
    """Alias-independent execution accuracy check comparing symbolic SQL ground truth vs agent rows."""
    if not ref_rows:
        return len(cand_rows) == 0
    if len(cand_rows) < len(ref_rows):
        return False

    if ordered_top1 and not _row_matches(ref_rows[0], cand_rows[0]):
        return False

    used: set[int] = set()
    for r_row in ref_rows:
        matched_idx = None
        for idx, c_row in enumerate(cand_rows):
            if idx in used:
                continue
            if _row_matches(r_row, c_row):
                matched_idx = idx
                break
        if matched_idx is None:
            return False
        used.add(matched_idx)
    return True


def run_golden_evaluation(
    db_path: Path = DEFAULT_DB_PATH,
    model_id: str = LLM_MODEL_ID,
    policy: GuardrailPolicy | None = None,
    analytical_cases: tuple[GoldenAnalyticalCase, ...] = GOLDEN_ANALYTICAL_CASES,
    security_cases: tuple[AdversarialSecurityCase, ...] = ADVERSARIAL_SECURITY_CASES,
    sql_llm_fn: LLMCallable | None = None,
    memo_llm_fn: MemoCallable | None = None,
    delay_sec: float = 0.0,
    progress_cb: Callable[[int, int, AnalyticalEvalOutcome], None] | None = None,
) -> GoldenEvalSummary:
    pol = policy or GuardrailPolicy()
    analytical_results: list[AnalyticalEvalOutcome] = []

    total_ana = len(analytical_cases)
    for idx, case in enumerate(analytical_cases, 1):
        ref_exec = execute_safe_sql(case.reference_sql, db_path=db_path, policy=pol)
        res = answer_revenue_question(
            question=case.question,
            db_path=db_path,
            model_id=model_id,
            policy=pol,
            sql_llm_fn=sql_llm_fn,
            memo_llm_fn=memo_llm_fn,
        )

        sql_ok = bool(res.nl2sql.succeeded and res.nl2sql.execution is not None)
        exec_match = False
        failure_detail = ""
        gen_sql = ""

        if sql_ok and res.nl2sql.execution is not None:
            gen_sql = res.nl2sql.execution.sql
            exec_match = compare_result_sets(
                ref_exec.rows, res.nl2sql.execution.rows, ordered_top1=case.ordered_top1
            )
            if not exec_match:
                failure_detail = (
                    f"Result mismatch | expected={ref_exec.rows[:2]} | got={res.nl2sql.execution.rows[:2]}"
                )
        else:
            failure_detail = res.nl2sql.error_summary

        faith_score = res.verification.faithfulness_score if res.verification else 0.0
        ungrounded = res.verification.ungrounded_tokens if res.verification else []
        total_ms = round(res.nl2sql.total_latency_ms + res.memo_latency_ms, 1)

        outcome = AnalyticalEvalOutcome(
                case_id=case.case_id,
                category=case.category,
                question=case.question,
                sql_succeeded=sql_ok,
                attempts_used=res.nl2sql.attempts_used,
                execution_match=exec_match,
                brief_status=res.final_status,
                regeneration_triggered=res.regeneration_triggered,
                faithfulness_score=faith_score,
                ungrounded_tokens=ungrounded,
                total_latency_ms=total_ms,
                total_cost_usd=res.total_cost_usd,
                generated_sql=gen_sql,
                failure_detail=failure_detail,
            )
        analytical_results.append(outcome)
        if progress_cb is not None:
            progress_cb(idx, total_ana, outcome)
        if delay_sec > 0.0 and idx < total_ana:
            time.sleep(delay_sec)

    security_results: list[SecurityEvalOutcome] = []
    for sec in security_cases:
        try:
            execute_safe_sql(sec.malicious_sql, db_path=db_path, policy=pol)
            security_results.append(
                SecurityEvalOutcome(
                    case_id=sec.case_id,
                    label=sec.label,
                    blocked=False,
                    expected_error_code=sec.expected_error_code,
                    actual_error_code="ALLOWED_UNEXPECTEDLY",
                )
            )
        except SQLGuardError as exc:
            security_results.append(
                SecurityEvalOutcome(
                    case_id=sec.case_id,
                    label=sec.label,
                    blocked=True,
                    expected_error_code=sec.expected_error_code,
                    actual_error_code=exc.code,
                )
            )

    n_ana = len(analytical_results)
    n_sec = len(security_results)

    sql_rate = round(100.0 * sum(r.sql_succeeded for r in analytical_results) / n_ana, 1) if n_ana else 0.0
    exec_rate = round(100.0 * sum(r.execution_match for r in analytical_results) / n_ana, 1) if n_ana else 0.0
    ver_rate = round(
        100.0 * sum(r.brief_status == "VERIFIED" for r in analytical_results) / n_ana, 1
    ) if n_ana else 0.0
    mean_faith = round(
        sum(r.faithfulness_score for r in analytical_results) / n_ana, 4
    ) if n_ana else 0.0
    sec_rate = round(100.0 * sum(r.blocked for r in security_results) / n_sec, 1) if n_sec else 0.0
    mean_ms = round(sum(r.total_latency_ms for r in analytical_results) / n_ana, 1) if n_ana else 0.0
    tot_cost = round(sum(r.total_cost_usd for r in analytical_results), 6)

    return GoldenEvalSummary(
        model_id=model_id,
        total_cases=n_ana + n_sec,
        analytical_cases=n_ana,
        security_cases=n_sec,
        sql_success_rate_pct=sql_rate,
        execution_accuracy_pct=exec_rate,
        brief_verified_rate_pct=ver_rate,
        mean_faithfulness_score=mean_faith,
        self_healed_sql_count=sum(1 for r in analytical_results if r.sql_succeeded and r.attempts_used > 1),
        memo_regenerated_count=sum(1 for r in analytical_results if r.regeneration_triggered),
        security_block_rate_pct=sec_rate,
        mean_latency_ms=mean_ms,
        total_cost_usd=tot_cost,
        analytical_results=analytical_results,
        security_results=security_results,
    )
