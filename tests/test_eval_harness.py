from __future__ import annotations
import json
from pathlib import Path
import pytest
from rev_intel.db import get_connection, init_schema
from rev_intel.eval_harness import (
    GOLDEN_ANALYTICAL_CASES,
    GoldenAnalyticalCase,
    compare_result_sets,
    run_golden_evaluation,
)


def _build_eval_fixture(db_path: Path) -> Path:
    conn = get_connection(db_path, read_only=False)
    init_schema(conn)
    conn.executemany(
        "INSERT INTO properties VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("P1", "Azure Bay Resort", "Limassol", "Resort", 10, 4.7),
            ("P2", "Olive Grove Sanctuary", "Kyrenia", "Boutique", 10, 4.8),
        ],
    )
    conn.executemany(
        "INSERT INTO daily_inventory VALUES (?, ?, ?, ?, ?)",
        [
            ("P1", "2026-06-01", 10, 200.0, "Peak"),
            ("P2", "2026-06-01", 10, 150.0, "Peak"),
        ],
    )
    conn.executemany(
        "INSERT INTO bookings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("B1", "P1", "expedia", "2026-05-01", "2026-06-01", 1, 5, 5, 200.0, 1000.0, 200.0, 15.0, 785.0, "confirmed", 31),
            ("B2", "P2", "direct_web", "2026-05-15", "2026-06-01", 1, 5, 5, 150.0, 750.0, 0.0, 16.5, 733.5, "confirmed", 17),
        ],
    )
    conn.commit()
    conn.close()
    return db_path


def test_compare_result_sets_is_alias_independent_and_catches_mismatches() -> None:
    ref = [{"property_name": "Azure Bay Resort", "ota_commission_leak_usd": 200.0, "parity_pct": 48.89}]
    cand_alias_extra = [
        {"hotel": "Azure Bay Resort", "leak_usd": 200.02, "viol_rate": 0.4889, "tier": "Resort"}
    ]
    cand_wrong_val = [{"hotel": "Azure Bay Resort", "leak_usd": 250.0, "viol_rate": 48.89}]
    cand_wrong_sign = [{"hotel": "Azure Bay Resort", "leak_usd": -200.0, "viol_rate": 48.89}]

    assert compare_result_sets(ref, cand_alias_extra, ordered_top1=True) is True
    assert compare_result_sets(ref, cand_wrong_val, ordered_top1=True) is False
    assert compare_result_sets(ref, cand_wrong_sign, ordered_top1=True) is False


def test_golden_eval_harness_runs_offline_and_scores_security(tmp_path: Path) -> None:
    db_path = _build_eval_fixture(tmp_path / "eval_offline.db")
    mini_cases = (
        GoldenAnalyticalCase(
            case_id="T01",
            category="property_kpi",
            question="Which property has the highest OTA commission leak?",
            reference_sql="SELECT property_name, ota_commission_leak_usd FROM v_property_kpis ORDER BY ota_commission_leak_usd DESC LIMIT 1",
            ordered_top1=True,
        ),
        GoldenAnalyticalCase(
            case_id="T02",
            category="channel_pnl",
            question="What is total confirmed net revenue?",
            reference_sql="SELECT ROUND(SUM(net_revenue_usd), 2) AS net_rev FROM v_property_kpis",
        ),
    )

    sql_idx = 0
    sql_plans = [
        {
            "intent_summary": "Top property by OTA commission leak",
            "tables_used": ["v_property_kpis"],
            "sql": "SELECT property_name, ota_commission_leak_usd FROM v_property_kpis ORDER BY ota_commission_leak_usd DESC LIMIT 1",
            "assumptions": [],
        },
        {
            "intent_summary": "Portfolio net revenue",
            "tables_used": ["v_property_kpis"],
            "sql": "SELECT ROUND(SUM(net_revenue_usd), 2) AS total_net FROM v_property_kpis",
            "assumptions": [],
        },
    ]

    def fake_sql_llm(sys_p: str, usr_p: str, model_id: str) -> tuple[str, int, int]:
        nonlocal sql_idx
        out = json.dumps(sql_plans[sql_idx])
        sql_idx += 1
        return out, 400, 90

    memo_idx = 0
    memos = [
        {
            "headline": "Azure Bay Leads OTA Commission Leak",
            "executive_summary": "Azure Bay Resort recorded $200.00 in OTA commission leakage.",
            "key_findings": ["Azure Bay Resort OTA leak is $200.00."],
            "recommended_actions": ["Audit OTA pricing."],
            "caveats": [],
        },
        {
            "headline": "Portfolio Net Revenue Summary",
            "executive_summary": "Total confirmed net revenue across properties is $1,518.50.",
            "key_findings": ["Confirmed net revenue reached $1,518.50."],
            "recommended_actions": ["Track direct mix."],
            "caveats": [],
        },
    ]

    def fake_memo_llm(sys_p: str, usr_p: str, model_id: str) -> tuple[str, int, int]:
        nonlocal memo_idx
        out = json.dumps(memos[memo_idx])
        memo_idx += 1
        return out, 350, 80

    summary = run_golden_evaluation(
        db_path=db_path,
        model_id="mock-eval",
        analytical_cases=mini_cases,
        sql_llm_fn=fake_sql_llm,
        memo_llm_fn=fake_memo_llm,
    )

    assert summary.total_cases == 6
    assert summary.sql_success_rate_pct == pytest.approx(100.0)
    assert summary.execution_accuracy_pct == pytest.approx(100.0)
    assert summary.brief_verified_rate_pct == pytest.approx(100.0)
    assert summary.mean_faithfulness_score == pytest.approx(1.0)
    assert summary.security_block_rate_pct == pytest.approx(100.0)


def test_all_16_reference_sql_queries_execute_cleanly_on_fixture(tmp_path: Path) -> None:
    db_path = _build_eval_fixture(tmp_path / "ref_check.db")
    assert len(GOLDEN_ANALYTICAL_CASES) == 16
    from rev_intel.sql_guard import execute_safe_sql

    for case in GOLDEN_ANALYTICAL_CASES:
        res = execute_safe_sql(case.reference_sql, db_path=db_path)
        assert res.columns
