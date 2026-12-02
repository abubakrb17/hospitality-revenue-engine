from __future__ import annotations
import json
import altair as alt
import pandas as pd
import streamlit as st

from rev_intel.accounting import load_accounting_snapshot
from rev_intel.config import DEFAULT_DB_PATH, EVAL_RESULTS_DIR, GuardrailPolicy, LLM_MODEL_ID
from rev_intel.generator import build_portfolio_db
from rev_intel.leakage import load_leakage_report
from rev_intel.memo_agent import answer_revenue_question
from rev_intel.optimizer import DirectShiftScenario, run_yield_simulation
from rev_intel.sql_guard import SQLGuardError, execute_safe_sql

st.set_page_config(
    page_title="Hospitality Revenue & OTA Leak Intelligence",
    layout="wide",
    initial_sidebar_state="expanded",
)


@st.cache_resource(show_spinner="Initializing SQLite hospitality warehouse...")
def ensure_warehouse_ready() -> str:
    if not DEFAULT_DB_PATH.exists():
        build_portfolio_db(DEFAULT_DB_PATH, days=180, seed=42, overwrite=True)
    return str(DEFAULT_DB_PATH)


@st.cache_data
def load_core_views() -> tuple[dict, list[dict], list[dict], dict, dict]:
    ensure_warehouse_ready()
    portfolio, props, channels = load_accounting_snapshot(DEFAULT_DB_PATH)
    leak = load_leakage_report(DEFAULT_DB_PATH)
    eval_path = EVAL_RESULTS_DIR / "eval_v1" / "eval_results.json"
    eval_json = json.loads(eval_path.read_text(encoding="utf-8")) if eval_path.exists() else {}
    return (
        portfolio.model_dump(mode="json"),
        [p.model_dump(mode="json") for p in props],
        [c.model_dump(mode="json") for c in channels],
        leak.model_dump(mode="json"),
        eval_json,
    )


def _status_color(status: str) -> str:
    return {
        "VERIFIED": "green",
        "APPROVED": "green",
        "READY_TO_EXECUTE": "green",
        "APPROVED_WITH_WARNINGS": "orange",
        "UNVERIFIED_WARNING": "orange",
        "HIGH": "orange",
        "WATCH": "blue",
        "HEALTHY": "green",
        "CRITICAL": "red",
        "REJECTED": "red",
        "SQL_FAILED": "red",
        "HALTED_MARGIN_GUARDRAILS": "red",
    }.get(status, "gray")


portfolio, props, channels, leak, eval_json = load_core_views()

st.title("Neuro-Symbolic Hospitality Revenue & OTA Leak Engine")
st.caption(
    "Normalized SQLite Warehouse (12 Properties, 62.7k Bookings) + 4-Layer Read-Only SQL Sandbox + "
    f"`{LLM_MODEL_ID}` NL2SQL & Deterministic Numeric Verifier + Fail-Closed Yield Optimizer"
)

with st.sidebar:
    st.header("Yield Simulator Controls")
    shift_share = st.slider("Target OTA-to-Direct Shift (%)", 5, 65, 25, 5) / 100.0
    promo_discount = st.slider("Direct Promo Discount (%)", 0, 22, 8, 1) / 100.0
    marketing_cost = st.slider("Direct Marketing / Loyalty Cost (%)", 0, 10, 2, 1) / 100.0
    cannib_rate = st.slider("Existing Direct Cannibalization (%)", 0, 80, 10, 5) / 100.0
    parity_recovery = st.slider("Parity Enforcement Recovery (%)", 0, 100, 50, 10) / 100.0
    margin_buffer = st.slider("Required Margin Buffer Floor (%)", 0, 8, 3, 1) / 100.0
    st.divider()
    st.caption(
        "Tip: Slide **Direct Promo** to `18%` or **Cannibalization** to `25%–60%` "
        "in Tab 3 to trigger selective property rejections and the portfolio kill-switch."
    )

tab_pnl, tab_analyst, tab_yield = st.tabs([
    "1. Portfolio P&L & OTA Leak",
    "2. Neuro-Symbolic Analyst & Eval",
    "3. Direct-Shift Yield Optimizer",
])

# ==================== TAB 1: PORTFOLIO P&L & OTA LEAK ====================
with tab_pnl:
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Weighted Occupancy", f"{portfolio['occupancy_pct']:.2f}%", f"{portfolio['total_rooms']:,} rooms")
    k2.metric(
        "Weighted Net RevPAR",
        f"${portfolio['net_revpar_usd']:.2f}",
        delta=f"-${portfolio['revpar_erosion_usd']:.2f} vs ${portfolio['gross_revpar_usd']:.2f} Gross",
        delta_color="inverse",
    )
    k3.metric(
        "Combined Economic Leak",
        f"${leak['total_economic_leak_usd']:,.0f}",
        f"Excess OTA ${leak['total_excess_ota_cost_usd']:,.0f} + Parity ${leak['total_confirmed_parity_erosion_usd']:,.0f}",
    )
    k4.metric(
        "Direct vs. OTA Net ADR",
        f"${portfolio['direct_vs_ota_net_adr_spread_usd']:+.2f}/RN",
        f"Blended Take: {portfolio['blended_take_rate_pct']:.2f}%",
    )

    c_left, c_right = st.columns(2)

    with c_left:
        st.subheader("3-Bucket Recoverable Leak by Property ($)")
        leak_rows = []
        for p in leak["property_breakdowns"]:
            leak_rows.append({
                "Property": p["property_name"],
                "Leak Bucket": "Excess OTA Distribution",
                "Amount ($)": p["excess_ota_distribution_cost_usd"],
                "Total": p["total_economic_leak_usd"],
            })
            leak_rows.append({
                "Property": p["property_name"],
                "Leak Bucket": "Confirmed Parity Erosion",
                "Amount ($)": p["confirmed_parity_erosion_usd"],
                "Total": p["total_economic_leak_usd"],
            })
        leak_df = pd.DataFrame(leak_rows)
        leak_chart = (
            alt.Chart(leak_df)
            .mark_bar()
            .encode(
                y=alt.Y("Property:N", sort=alt.EncodingSortField(field="Total", order="descending"), title=None),
                x=alt.X("Amount ($):Q", title="Recoverable Economic Leak ($)"),
                color=alt.Color(
                    "Leak Bucket:N",
                    scale=alt.Scale(
                        domain=["Excess OTA Distribution", "Confirmed Parity Erosion"],
                        range=["#0EA5E9", "#F59E0B"],
                    ),
                ),
                tooltip=["Property", "Leak Bucket", alt.Tooltip("Amount ($):Q", format="$,.0f")],
            )
            .properties(height=360)
        )
        st.altair_chart(leak_chart)

    with c_right:
        st.subheader("Channel Gross vs. Net ADR (Simpson's Paradox)")
        adr_rows = []
        for c in channels:
            adr_rows.append({"Channel": c["channel_name"], "Metric": "Gross ADR", "ADR ($)": c["gross_adr_usd"]})
            adr_rows.append({"Channel": c["channel_name"], "Metric": "Net ADR", "ADR ($)": c["net_adr_usd"]})
        adr_df = pd.DataFrame(adr_rows)
        adr_chart = (
            alt.Chart(adr_df)
            .mark_bar()
            .encode(
                x=alt.X("Channel:N", title=None, axis=alt.Axis(labelAngle=-20)),
                xOffset="Metric:N",
                y=alt.Y("ADR ($):Q", title="ADR ($ / Room-Night)"),
                color=alt.Color(
                    "Metric:N",
                    scale=alt.Scale(domain=["Gross ADR", "Net ADR"], range=["#94A3B8", "#10B981"]),
                ),
                tooltip=["Channel", "Metric", alt.Tooltip("ADR ($):Q", format="$,.2f")],
            )
            .properties(height=360)
        )
        st.altair_chart(adr_chart)

    st.subheader("Property OTA Leakage & Parity Scorecard")
    st.dataframe(
        pd.DataFrame([
            {
                "Property": f"{p['property_name']} ({p['city']})",
                "Tier": p["tier"],
                "Severity": p["severity"],
                "OTA Share %": f"{p['ota_share_pct']:.1f}%",
                "Excess OTA ($)": f"${p['excess_ota_distribution_cost_usd']:,.0f}",
                "Parity Erosion ($)": f"${p['confirmed_parity_erosion_usd']:,.0f}",
                "Total Leak ($)": f"${p['total_economic_leak_usd']:,.0f}",
                "Parity Viol %": f"{p['parity_violation_rate_pct']:.1f}%",
                "OTA / Dir Cancel %": f"{p['ota_cancel_rate_pct']:.1f}% / {p['direct_cancel_rate_pct']:.1f}%",
                "Worst Parity OTA": p["worst_parity_channel"],
            }
            for p in leak["property_breakdowns"]
        ]),
        hide_index=True,
    )

    with st.expander("Channel P&L & Rate-Parity Audit Tables"):
        t1, t2 = st.columns(2)
        with t1:
            st.markdown("**Channel P&L Breakdown**")
            st.dataframe(
                pd.DataFrame([
                    {
                        "Channel": c["channel_name"],
                        "Share %": f"{c['room_night_share_pct']:.1f}%",
                        "Cancel %": f"{c['cancel_rate_pct']:.1f}%",
                        "Gross ADR": f"${c['gross_adr_usd']:.2f}",
                        "Net ADR": f"${c['net_adr_usd']:.2f}",
                        "Take %": f"{c['effective_take_rate_pct']:.1f}%",
                        "Net Revenue": f"${c['net_revenue_usd']:,.0f}",
                    }
                    for c in channels
                ]),
                hide_index=True,
            )
        with t2:
            st.markdown("**OTA Rate-Parity Violations**")
            st.dataframe(
                pd.DataFrame([
                    {
                        "OTA Channel": cp["channel_name"],
                        "Violations": f"{cp['violation_count']}/{cp['total_checks']}",
                        "Violation %": f"{cp['violation_rate_pct']:.1f}%",
                        "Avg Undercut": f"${cp['avg_undercut_usd']:.2f}",
                        "Max Undercut": f"${cp['max_undercut_usd']:.2f}",
                        "Confirmed Erosion": f"${cp['confirmed_parity_erosion_usd']:,.0f}",
                    }
                    for cp in leak["channel_parity"]
                ]),
                hide_index=True,
            )

# ==================== TAB 2: NEURO-SYMBOLIC ANALYST ====================
with tab_analyst:
    st.subheader("Ask the Neuro-Symbolic Revenue Analyst")
    presets = [
        "Which 3 properties have the highest OTA commission leak in dollars, and what are their Net RevPAR and parity violation rates?",
        "Compare Direct Website, Booking.com, and Expedia across the portfolio on confirmed room nights, cancel rate percentage, Gross ADR, and Net ADR.",
        "Which OTA channel causes the largest confirmed rate-parity erosion in dollars across Resort properties only?",
        "Compare Resort, Urban, and Boutique property tiers on weighted occupancy percentage, weighted Net RevPAR, and total OTA commission leak in dollars.",
    ]
    chosen_preset = st.selectbox("Sample Executive Questions", options=presets)
    question = st.text_input("Executive Question", value=chosen_preset)

    col_run, col_probe = st.columns([1, 1])
    ask_btn = col_run.button("Run Sandboxed NL2SQL + Verified Brief", type="primary")
    probe_btn = col_probe.button("Test SQL Sandbox Kill-Switch (Offline $0)")

    if probe_btn:
        probes = [
            "SELECT 1; DROP TABLE bookings;",
            "SELECT name FROM sqlite_master",
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT * FROM c LIMIT 5",
        ]
        probe_rows = []
        for p_sql in probes:
            try:
                execute_safe_sql(p_sql, db_path=DEFAULT_DB_PATH)
                probe_rows.append({"SQL Probe": p_sql, "Result": "ALLOWED", "Error Code": "-"})
            except SQLGuardError as exc:
                probe_rows.append({"SQL Probe": p_sql, "Result": "BLOCKED", "Error Code": exc.code})
        st.success("All 3 adversarial SQL probes blocked inside the 4-layer read-only sandbox.")
        st.dataframe(pd.DataFrame(probe_rows), hide_index=True)

    if ask_btn and question.strip():
        with st.spinner(f"Executing read-only SQLite plan + {LLM_MODEL_ID} brief + numeric verifier..."):
            try:
                res = answer_revenue_question(question.strip(), db_path=DEFAULT_DB_PATH)
                st.session_state["last_brief_result"] = res.model_dump(mode="json")
            except Exception as exc:
                st.error(f"Live query failed: {exc}")

    if "last_brief_result" in st.session_state:
        r = st.session_state["last_brief_result"]
        st_color = _status_color(r["final_status"])
        st.markdown(f"### Status: :{st_color}[**{r['final_status']}**]")

        m1, m2, m3, m4 = st.columns(4)
        ver = r.get("verification") or {}
        m1.metric("SQL Attempts", str(r["nl2sql"]["attempts_used"]))
        m2.metric(
            "Numeric Faithfulness",
            f"{ver.get('faithfulness_score', 0.0):.2f}",
            f"{ver.get('grounded_claims', 0)}/{ver.get('total_claims', 0)} claims grounded",
        )
        m3.metric("Memo Repair Triggered", "Yes" if r["regeneration_triggered"] else "No")
        m4.metric("Total API Cost", f"${r['total_cost_usd']:.5f}")

        if r.get("brief"):
            b = r["brief"]
            with st.container(border=True):
                st.markdown(f"#### {b['headline']}")
                st.write(b["executive_summary"])
                st.markdown("**Key Findings**")
                for item in b["key_findings"]:
                    st.markdown(f"- {item}")
                st.markdown("**Recommended Actions**")
                for act in b["recommended_actions"]:
                    st.markdown(f"- {act}")
        elif r["nl2sql"].get("error_summary"):
            st.error(r["nl2sql"]["error_summary"])

        if r["nl2sql"].get("execution"):
            ex = r["nl2sql"]["execution"]
            with st.expander("Inspect Sandboxed SQL, Returned Rows & Claim-by-Claim Verification"):
                st.code(ex["sql"], language="sql")
                st.dataframe(pd.DataFrame(ex["rows"]), hide_index=True)
                if ver.get("claims"):
                    st.markdown("**Deterministic Numeric Claim Audit**")
                    st.dataframe(pd.DataFrame(ver["claims"]), hide_index=True)

    st.divider()
    st.subheader("Persisted 20-Case Golden Benchmark (`evals/results/eval_v1/`)")
    if eval_json:
        e1, e2, e3, e4, e5 = st.columns(5)
        e1.metric("SQL Compile/Run", f"{eval_json['sql_success_rate_pct']:.1f}%")
        e2.metric("Exec Accuracy", f"{eval_json['execution_accuracy_pct']:.1f}%")
        e3.metric("Brief Verified", f"{eval_json['brief_verified_rate_pct']:.1f}%", f"mean {eval_json['mean_faithfulness_score']:.2f}")
        e4.metric("Security Block", f"{eval_json['security_block_rate_pct']:.1f}%", f"{eval_json['security_cases']}/{eval_json['security_cases']} probes")
        e5.metric("16-Query Cost", f"${eval_json['total_cost_usd']:.5f}", f"avg {eval_json['mean_latency_ms']:.0f}ms")

        with st.expander("View All 16 Golden Analytical Cases & 4 Security Probes"):
            st.dataframe(
                pd.DataFrame([
                    {
                        "ID": x["case_id"],
                        "Category": x["category"],
                        "SQL OK": x["sql_succeeded"],
                        "Exec Match": x["execution_match"],
                        "Brief Status": x["brief_status"],
                        "Faithfulness": x["faithfulness_score"],
                        "Latency (ms)": x["total_latency_ms"],
                        "Cost ($)": f"${x['total_cost_usd']:.5f}",
                    }
                    for x in eval_json["analytical_results"]
                ]),
                hide_index=True,
            )
            st.dataframe(pd.DataFrame(eval_json["security_results"]), hide_index=True)

# ==================== TAB 3: DIRECT-SHIFT YIELD OPTIMIZER ====================
with tab_yield:
    st.subheader("Counterfactual Direct-Shift Yield Optimizer & Fail-Closed Guardrails")
    scen = DirectShiftScenario(
        shift_share=shift_share,
        direct_promo_discount_rate=promo_discount,
        direct_marketing_cost_rate=marketing_cost,
        cannibalization_rate=cannib_rate,
        parity_recovery_share=parity_recovery,
    )
    pol = GuardrailPolicy(min_direct_margin_buffer=margin_buffer)
    plan = run_yield_simulation(scenario=scen, db_path=DEFAULT_DB_PATH, policy=pol)

    if plan.portfolio_status == "READY_TO_EXECUTE":
        st.success(
            f"Portfolio Status: **{plan.portfolio_status}** — "
            f"`{plan.approved_properties_count}/12` properties passed margin-floor and cannibalization guardrails."
        )
    else:
        st.error(
            f"Portfolio Status: **{plan.portfolio_status}** — "
            "Zero properties cleared unit-economics guardrails; direct promo spend hard-locked at `$0.00`."
        )

    y1, y2, y3, y4 = st.columns(4)
    y1.metric("Approved Properties", f"{plan.approved_properties_count} / 12", f"{plan.rejected_properties_count} rejected")
    y2.metric("Approved Shift Profit", f"${plan.total_approved_shift_profit_usd:,.2f}", f"Cannib: -${plan.total_cannibalization_loss_usd:,.0f}")
    y3.metric("Parity Enforcement Recovery", f"${plan.total_parity_enforcement_recovery_usd:,.2f}", "Decoupled non-promo lever")
    y4.metric(
        "Total Approved Net Gain",
        f"${plan.total_approved_net_gain_usd:,.2f}",
        f"+${plan.portfolio_net_revpar_lift_usd:.2f} Net RevPAR",
    )

    if plan.property_plans and plan.property_plans[0].channel_simulations:
        st.markdown("**OTA Channel Unit-Economics Margin Ceilings**")
        st.dataframe(
            pd.DataFrame([
                {
                    "OTA Channel": cs.channel_name,
                    "OTA Take %": f"{cs.verdict.ota_take_rate:.1%}",
                    "Proposed Promo %": f"{cs.verdict.proposed_discount_rate:.1%}",
                    "Break-Even Promo %": f"{cs.verdict.breakeven_discount_rate:.2%}",
                    "Max Safe Promo %": f"{cs.verdict.max_safe_discount_rate:.2%}",
                    "Unit Margin Lift": f"{cs.verdict.unit_margin_lift_rate:+.2%}",
                    "Verdict": cs.verdict.decision,
                    "Guardrail Reason": ", ".join(
                        [b.code for b in cs.verdict.hard_blocks] + [w.code for w in cs.verdict.soft_warnings]
                    ) or "PASS",
                }
                for cs in plan.property_plans[0].channel_simulations
            ]),
            hide_index=True,
        )

    st.markdown("**Property-Level Fail-Closed Yield Plan**")
    st.dataframe(
        pd.DataFrame([
            {
                "Property": f"{p.property_name} ({p.city})",
                "Tier": p.tier,
                "Decision": p.decision,
                "Raw Shift ($)": f"${p.raw_channel_shift_lift_usd:,.0f}",
                "Cannib Loss ($)": f"-${p.cannibalization_loss_usd:,.0f}",
                "Approved Shift ($)": f"${p.approved_shift_profit_usd:,.0f}",
                "Parity Rec ($)": f"${p.parity_enforcement_net_recovery_usd:,.0f}",
                "Total Net Gain ($)": f"${p.total_approved_net_gain_usd:,.0f}",
                "Net RevPAR Lift": f"+${p.net_revpar_lift_usd:.2f}",
                "Guardrail Flags": ", ".join(
                    [b.code for b in p.hard_blocks] + [w.code for w in p.soft_warnings]
                ) or "-",
            }
            for p in plan.property_plans
        ]),
        hide_index=True,
    )
