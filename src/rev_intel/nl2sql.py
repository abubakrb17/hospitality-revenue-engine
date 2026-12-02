from __future__ import annotations
import os
import sqlite3
import time
from pathlib import Path
from typing import Callable, Literal
from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from rev_intel.config import DEFAULT_DB_PATH, PROJECT_ROOT, GuardrailPolicy, LLM_MODEL_ID
from rev_intel.db import get_connection, get_schema_ddl
from rev_intel.sql_guard import SQLExecutionResult, SQLGuardError, execute_safe_sql

NL2SQL_PROMPT_VERSION = "v1.0"
INPUT_COST_PER_1M = 0.10
OUTPUT_COST_PER_1M = 0.40

AttemptStatus = Literal["SUCCESS", "SQL_ERROR", "GUARD_BLOCKED", "SCHEMA_ERROR"]

# Explicit write/injection attempts fail fast rather than getting retry feedback
FATAL_GUARD_CODES: frozenset[str] = frozenset({
    "NON_SELECT_STATEMENT",
    "FORBIDDEN_KEYWORD",
    "STACKED_QUERY",
    "SYSTEM_CATALOG_BLOCKED",
})

SYSTEM_INSTRUCTIONS = """You are a principal hospitality revenue analytics SQL engineer writing read-only SQLite queries.

Strict rules:
1. Output a single valid SQLite SELECT or WITH query matching the JSON schema. Never emit INSERT, UPDATE, DELETE, DROP, ALTER, PRAGMA, ATTACH, or WITH RECURSIVE.
2. Only reference tables and views present in the provided schema DDL:
  - Base tables: properties, channels, daily_inventory, bookings, rate_shop_snapshots
  - Canonical views: v_property_kpis, v_channel_pnl
3. Prefer canonical views (`v_property_kpis`, `v_channel_pnl`) when they directly answer the question, because they already prevent multi-table join fan-out.
4. Hospitality accounting conventions:
  - Only `status = 'confirmed'` bookings count toward confirmed room nights, gross/net revenue, ADR, RevPAR, and OTA commission leak.
  - `status = 'cancelled'` gross revenue is Cancelled Revenue Drag (never add it to confirmed revenue).
  - Never average property-level percentages or RevPARs; always compute weighted ratios as SUM(numerator) / NULLIF(SUM(denominator), 0).
  - For confirmed rate-parity erosion dollars, join `bookings b` (where `b.status = 'confirmed'`) to `rate_shop_snapshots r` on `b.property_id = r.property_id AND b.channel_id = r.channel_id AND b.check_in = r.stay_date` and sum `CASE WHEN r.is_parity_violation = 1 THEN b.room_nights * r.undercut_usd ELSE 0.0 END`.
5. Use clear snake_case column aliases and ROUND(..., 2) for dollar and percentage outputs. Keep result sets concise (use ORDER BY and LIMIT when ranking)."""


class SQLQueryPlan(BaseModel):
    """Strict local Pydantic contract for an LLM-generated SQL plan."""

    model_config = ConfigDict(extra="forbid")

    intent_summary: str = Field(min_length=5, max_length=300)
    tables_used: list[str] = Field(min_length=1)
    sql: str = Field(min_length=10)
    assumptions: list[str] = Field(default_factory=list)


class _GeminiSQLPlanWireSchema(SQLQueryPlan):
    """Wire schema for Gemini API (omits additionalProperties rejected by response_schema)."""

    model_config = ConfigDict(extra="ignore")


class SQLAttemptRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt_num: int = Field(ge=1)
    status: AttemptStatus
    sql: str = ""
    error_message: str = ""
    latency_ms: float = Field(ge=0.0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    estimated_cost_usd: float = Field(ge=0.0)


class NL2SQLResult(BaseModel):
    """Auditable outcome of the self-healing NL2SQL pipeline."""

    model_config = ConfigDict(extra="forbid")

    question: str
    model_id: str
    prompt_version: str = NL2SQL_PROMPT_VERSION
    succeeded: bool
    attempts_used: int = Field(ge=1)
    final_plan: SQLQueryPlan | None = None
    execution: SQLExecutionResult | None = None
    attempt_history: list[SQLAttemptRecord]
    total_latency_ms: float = Field(ge=0.0)
    total_cost_usd: float = Field(ge=0.0)
    error_summary: str = ""


LLMCallable = Callable[[str, str, str], tuple[str, int, int]]


def _default_gemini_sql_call(
    system_prompt: str, user_prompt: str, model_id: str
) -> tuple[str, int, int]:
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is missing. Add GEMINI_API_KEY=... to ~/projects/hospitality-revenue-engine/.env"
        )
    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model_id,
        contents=user_prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=_GeminiSQLPlanWireSchema,
        ),
    )
    raw_text = (response.text or "").strip()
    if not raw_text:
        raise ValueError("NL2SQL model returned an empty response.")
    usage = getattr(response, "usage_metadata", None)
    in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
    out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
    return raw_text, in_tok, out_tok


def _estimate_cost(in_tok: int, out_tok: int) -> float:
    return round(
        (in_tok / 1_000_000.0) * INPUT_COST_PER_1M
        + (out_tok / 1_000_000.0) * OUTPUT_COST_PER_1M,
        6,
    )


def _build_user_prompt(
    question: str,
    schema_ddl: str,
    max_rows: int,
    previous_error: tuple[str, str] | None = None,
) -> str:
    base = (
        f"Database Schema DDL:\n```sql\n{schema_ddl}\n```\n\n"
        f"Row Cap: queries return at most {max_rows} rows.\n"
        f"Executive Question: {question}"
    )
    if previous_error is not None:
        bad_sql, err_msg = previous_error
        base += (
            "\n\nYour previous SQL attempt failed. Fix the exact error below and return a corrected JSON plan.\n"
            f"Failed SQL:\n```sql\n{bad_sql}\n```\n"
            f"Error Message: {err_msg}"
        )
    return base


def run_nl2sql(
    question: str,
    db_path: Path = DEFAULT_DB_PATH,
    model_id: str = LLM_MODEL_ID,
    policy: GuardrailPolicy | None = None,
    llm_fn: LLMCallable | None = None,
) -> NL2SQLResult:
    """Translate a natural-language hospitality question into sandboxed SQL with self-healing retries."""
    pol = policy or GuardrailPolicy()
    caller = llm_fn or _default_gemini_sql_call

    with get_connection(db_path, read_only=True) as conn:
        schema_ddl = get_schema_ddl(conn)

    max_attempts = 1 + pol.max_sql_retries
    history: list[SQLAttemptRecord] = []
    previous_error: tuple[str, str] | None = None
    last_error = ""

    for attempt in range(1, max_attempts + 1):
        user_prompt = _build_user_prompt(question, schema_ddl, pol.max_sql_rows, previous_error)
        t0 = time.perf_counter()
        raw_json, in_tok, out_tok = caller(SYSTEM_INSTRUCTIONS, user_prompt, model_id)
        llm_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        cost = _estimate_cost(in_tok, out_tok)

        try:
            plan = SQLQueryPlan.model_validate_json(raw_json)
        except ValidationError as exc:
            last_error = f"Pydantic schema validation failed: {exc.errors()[0]['msg']}"
            history.append(
                SQLAttemptRecord(
                    attempt_num=attempt,
                    status="SCHEMA_ERROR",
                    sql="",
                    error_message=last_error,
                    latency_ms=llm_ms,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    estimated_cost_usd=cost,
                )
            )
            previous_error = (raw_json[:300], last_error)
            continue

        try:
            execution = execute_safe_sql(plan.sql, db_path=db_path, policy=pol)
        except SQLGuardError as exc:
            last_error = str(exc)
            history.append(
                SQLAttemptRecord(
                    attempt_num=attempt,
                    status="GUARD_BLOCKED",
                    sql=plan.sql,
                    error_message=last_error,
                    latency_ms=llm_ms,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    estimated_cost_usd=cost,
                )
            )
            if exc.code in FATAL_GUARD_CODES:
                break
            previous_error = (plan.sql, last_error)
            continue
        except sqlite3.Error as exc:
            last_error = f"SQLite execution error: {exc}"
            history.append(
                SQLAttemptRecord(
                    attempt_num=attempt,
                    status="SQL_ERROR",
                    sql=plan.sql,
                    error_message=last_error,
                    latency_ms=llm_ms,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    estimated_cost_usd=cost,
                )
            )
            previous_error = (plan.sql, last_error)
            continue

        history.append(
            SQLAttemptRecord(
                attempt_num=attempt,
                status="SUCCESS",
                sql=execution.sql,
                error_message="",
                latency_ms=round(llm_ms + execution.execution_ms, 1),
                input_tokens=in_tok,
                output_tokens=out_tok,
                estimated_cost_usd=cost,
            )
        )
        return NL2SQLResult(
            question=question,
            model_id=model_id,
            succeeded=True,
            attempts_used=attempt,
            final_plan=plan,
            execution=execution,
            attempt_history=history,
            total_latency_ms=round(sum(h.latency_ms for h in history), 1),
            total_cost_usd=round(sum(h.estimated_cost_usd for h in history), 6),
            error_summary="",
        )

    return NL2SQLResult(
        question=question,
        model_id=model_id,
        succeeded=False,
        attempts_used=len(history),
        final_plan=None,
        execution=None,
        attempt_history=history,
        total_latency_ms=round(sum(h.latency_ms for h in history), 1),
        total_cost_usd=round(sum(h.estimated_cost_usd for h in history), 6),
        error_summary=last_error,
    )
