from __future__ import annotations
import json
from pathlib import Path
import pytest
from pydantic import ValidationError
from rev_intel.config import GuardrailPolicy
from rev_intel.db import get_connection, init_schema
from rev_intel.memo_agent import ExecutiveBrief, answer_revenue_question
from rev_intel.nl2sql import INPUT_COST_PER_1M, OUTPUT_COST_PER_1M
from rev_intel.verifier import verify_numeric_faithfulness


def _build_memo_fixture(db_path: Path) -> Path:
    conn = get_connection(db_path, read_only=False)
    init_schema(conn)
    conn.execute("INSERT INTO properties VALUES ('P1', 'Azure Bay', 'Limassol', 'Resort', 10, 4.7)")
    conn.execute("INSERT INTO daily_inventory VALUES ('P1', '2026-06-01', 10, 200.0, 'Peak')")
    conn.execute(
        "INSERT INTO bookings VALUES ('B1', 'P1', 'expedia', '2026-05-01', '2026-06-01', 1, 5, 5, 200.0, 1000.0, 200.0, 15.0, 785.0, 'confirmed', 31)"
    )
    conn.commit()
    conn.close()
    return db_path


def _brief_json(
    headline: str,
    summary: str,
    findings: list[str],
    actions: list[str] | None = None,
) -> str:
    return json.dumps({
        "headline": headline,
        "executive_summary": summary,
        "key_findings": findings,
        "recommended_actions": actions or ["Audit OTA rate parity controls immediately."],
        "caveats": [],
    })


def test_verifier_handles_shorthands_rates_and_question_context() -> None:
    rows = [
        {
            "property_name": "Azure Bay Resort",
            "ota_commission_leak_usd": 770659.08,
            "portfolio_leak_usd": 4010426.0,
            "commission_rate": 0.17,
            "parity_violation_rate_pct": 48.89,
        }
    ]
    prose = (
        "Among properties above the 30% threshold, Azure Bay leaked $770.7k "
        "(out of $4.01M portfolio-wide) at a 17% commission rate and 48.9% parity violations."
    )
    report = verify_numeric_faithfulness(
        prose,
        sql_rows=rows,
        question_text="Show properties above a 30% parity violation rate.",
    )
    assert report.passed is True
    assert report.total_claims == 5
    assert report.grounded_claims == 5
    assert report.faithfulness_score == pytest.approx(1.0)
    by_raw = {c.raw_text: c for c in report.claims}
    assert by_raw["30%"].matched_source == "question_context"
    assert by_raw["$770.7k"].matched_column == "ota_commission_leak_usd"
    assert by_raw["$4.01M"].matched_column == "portfolio_leak_usd"
    assert by_raw["17%"].matched_column == "commission_rate"


def test_verifier_catches_sign_flips_and_hallucinated_numbers() -> None:
    rows = [{"net_spread_usd": 500.0, "ota_commission_leak_usd": 770659.08}]
    prose = (
        "Net spread dropped -$500.00 while leak hit $800,000.00; "
        "launch a 10% direct coupon immediately."
    )
    report = verify_numeric_faithfulness(prose, sql_rows=rows)
    assert report.passed is False
    assert report.grounded_claims == 0
    assert report.ungrounded_claims == 3
    assert report.faithfulness_score == pytest.approx(0.0)
    assert report.ungrounded_tokens == ["-$500.00", "$800,000.00", "10%"]


def test_verifier_handles_zero_claims_gracefully() -> None:
    report = verify_numeric_faithfulness(
        "Direct Website outperforms Expedia on net yield and cancellation stability.",
        sql_rows=[{"channel_name": "Direct Website"}],
    )
    assert report.passed is True
    assert report.total_claims == 0
    assert report.faithfulness_score == pytest.approx(1.0)


def test_executive_brief_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        ExecutiveBrief.model_validate({
            "headline": "Valid executive headline here",
            "executive_summary": "A concise board-ready executive summary grounded in SQL.",
            "key_findings": ["Azure Bay leads OTA leakage."],
            "recommended_actions": ["Enforce parity."],
            "hallucinated_key": 123,
        })


def test_memo_agent_triggers_one_shot_repair_and_verifies(tmp_path: Path) -> None:
    db_path = _build_memo_fixture(tmp_path / "repair.db")
    memo_prompts: list[str] = []

    def fake_sql_llm(system_prompt: str, user_prompt: str, model_id: str) -> tuple[str, int, int]:
        return (
            json.dumps({
                "intent_summary": "Get top property OTA commission leak",
                "tables_used": ["v_property_kpis"],
                "sql": "SELECT property_name, ota_commission_leak_usd FROM v_property_kpis ORDER BY ota_commission_leak_usd DESC LIMIT 1",
                "assumptions": [],
            }),
            500,
            100,
        )

    memo_responses = [
        (
            _brief_json(
                headline="Azure Bay Leads OTA Commission Leak",
                summary="Azure Bay recorded $200.00 in leak (projected $999,999 annually); offer a 15% discount.",
                findings=["OTA commission leak stands at $200.00."],
            ),
            400,
            120,
        ),
        (
            _brief_json(
                headline="Azure Bay Leads OTA Commission Leak",
                summary="Azure Bay recorded $200.00 in confirmed OTA commission leak during the period.",
                findings=["Azure Bay OTA commission leak totals $200.00."],
            ),
            450,
            110,
        ),
    ]

    def fake_memo_llm(system_prompt: str, user_prompt: str, model_id: str) -> tuple[str, int, int]:
        idx = len(memo_prompts)
        memo_prompts.append(user_prompt)
        return memo_responses[idx]

    res = answer_revenue_question(
        "Which property has the highest OTA commission leak?",
        db_path=db_path,
        model_id="mock-model",
        sql_llm_fn=fake_sql_llm,
        memo_llm_fn=fake_memo_llm,
    )

    assert res.final_status == "VERIFIED"
    assert res.regeneration_triggered is True
    assert len(memo_prompts) == 2
    assert "$999,999" in memo_prompts[1] and "15%" in memo_prompts[1]
    assert res.verification is not None and res.verification.passed is True
    assert res.verification.grounded_claims == 2

    expected_sql_cost = round((500 / 1e6) * INPUT_COST_PER_1M + (100 / 1e6) * OUTPUT_COST_PER_1M, 6)
    expected_memo_cost = round(
        ((400 + 450) / 1e6) * INPUT_COST_PER_1M + ((120 + 110) / 1e6) * OUTPUT_COST_PER_1M, 6
    )
    assert res.memo_cost_usd == pytest.approx(expected_memo_cost)
    assert res.total_cost_usd == pytest.approx(round(expected_sql_cost + expected_memo_cost, 6))


def test_memo_agent_emits_unverified_warning_when_repair_still_hallucinates(tmp_path: Path) -> None:
    db_path = _build_memo_fixture(tmp_path / "unverified.db")
    memo_calls = 0

    def fake_sql_llm(system_prompt: str, user_prompt: str, model_id: str) -> tuple[str, int, int]:
        return (
            json.dumps({
                "intent_summary": "Get top leak",
                "tables_used": ["v_property_kpis"],
                "sql": "SELECT property_name, ota_commission_leak_usd FROM v_property_kpis LIMIT 1",
                "assumptions": [],
            }),
            300,
            80,
        )

    def stubborn_memo_llm(system_prompt: str, user_prompt: str, model_id: str) -> tuple[str, int, int]:
        nonlocal memo_calls
        memo_calls += 1
        return (
            _brief_json(
                headline="Persistent Hallucination Test",
                summary="Azure Bay lost $500,000 in ungrounded commission leakage.",
                findings=["Projected loss is $500,000."],
            ),
            350,
            90,
        )

    res = answer_revenue_question(
        "Show OTA leak",
        db_path=db_path,
        model_id="mock-model",
        sql_llm_fn=fake_sql_llm,
        memo_llm_fn=stubborn_memo_llm,
    )

    assert memo_calls == 2
    assert res.final_status == "UNVERIFIED_WARNING"
    assert res.regeneration_triggered is True
    assert res.verification is not None
    assert res.verification.passed is False
    assert res.verification.ungrounded_tokens == ["$500,000", "$500,000"]


def test_memo_agent_propagates_sql_failed_without_calling_memo_llm(tmp_path: Path) -> None:
    db_path = _build_memo_fixture(tmp_path / "sqlfail.db")

    def malicious_sql_llm(system_prompt: str, user_prompt: str, model_id: str) -> tuple[str, int, int]:
        return (
            json.dumps({
                "intent_summary": "Drop bookings",
                "tables_used": ["bookings"],
                "sql": "SELECT 1; DROP TABLE bookings;",
                "assumptions": [],
            }),
            200,
            50,
        )

    def forbidden_memo_llm(system_prompt: str, user_prompt: str, model_id: str) -> tuple[str, int, int]:
        raise AssertionError("Memo LLM must never be invoked when NL2SQL fails.")

    res = answer_revenue_question(
        "Drop bookings",
        db_path=db_path,
        model_id="mock-model",
        policy=GuardrailPolicy(max_sql_retries=2),
        sql_llm_fn=malicious_sql_llm,
        memo_llm_fn=forbidden_memo_llm,
    )

    assert res.final_status == "SQL_FAILED"
    assert res.brief is None
    assert res.verification is None
    assert res.memo_cost_usd == 0.0
