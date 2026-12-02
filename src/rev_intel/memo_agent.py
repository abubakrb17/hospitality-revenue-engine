from __future__ import annotations
import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Literal
from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field
from rev_intel.config import DEFAULT_DB_PATH, PROJECT_ROOT, GuardrailPolicy, LLM_MODEL_ID
from rev_intel.nl2sql import (
    INPUT_COST_PER_1M,
    OUTPUT_COST_PER_1M,
    LLMCallable,
    NL2SQLResult,
    run_nl2sql,
)
from rev_intel.verifier import NumericVerificationReport, verify_numeric_faithfulness

MEMO_PROMPT_VERSION = "v1.0"
BriefStatus = Literal["VERIFIED", "UNVERIFIED_WARNING", "SQL_FAILED"]

MEMO_SYSTEM_PROMPT = """You are a Chief Revenue Officer (CRO) advisor writing a concise, board-ready hospitality revenue brief.

Strict grounding rules:
1. Base every claim exclusively on the provided SQL query and returned rows.
2. NEVER perform mental arithmetic (do NOT sum, subtract, multiply, or average numbers in prose unless that exact figure already appears as a column value in the SQL rows).
3. Match the exact sign of every SQL value (e.g., if a column `revpar_erosion_usd` is `24.11`, write "$24.11 erosion", not "-$24.11").
4. Standard currency/percentage formatting of SQL values is allowed (e.g., `$770,659.08` or `$770.7k`, `48.89%` or `48.9%`), as long as every `$` and `%` figure traces directly to a SQL row.
5. Never invent industry benchmarks, targets, or promo percentages (like "offer a 10% discount") unless that number appears in the SQL rows or the user's question—state qualitative levers instead (e.g., "member-only direct perks" or "parity enforcement")."""


class ExecutiveBrief(BaseModel):
    """Strict local Pydantic schema for a structured CRO brief."""

    model_config = ConfigDict(extra="forbid")

    headline: str = Field(min_length=10, max_length=180)
    executive_summary: str = Field(min_length=20, max_length=900)
    key_findings: list[str] = Field(min_length=1, max_length=6)
    recommended_actions: list[str] = Field(min_length=1, max_length=5)
    caveats: list[str] = Field(default_factory=list, max_length=4)

    def combined_text(self) -> str:
        parts = [self.headline, self.executive_summary]
        parts.extend(self.key_findings)
        parts.extend(self.recommended_actions)
        parts.extend(self.caveats)
        return "\n".join(parts)


class _GeminiBriefWireSchema(ExecutiveBrief):
    """Wire schema for Gemini API (omits additionalProperties rejected by response_schema)."""

    model_config = ConfigDict(extra="ignore")


class VerifiedBriefResult(BaseModel):
    """End-to-end neuro-symbolic output: sandboxed SQL + structured brief + numeric faithfulness audit."""

    model_config = ConfigDict(extra="forbid")

    question: str
    model_id: str
    prompt_version: str = MEMO_PROMPT_VERSION
    final_status: BriefStatus
    regeneration_triggered: bool = False
    nl2sql: NL2SQLResult
    brief: ExecutiveBrief | None = None
    verification: NumericVerificationReport | None = None
    memo_latency_ms: float = Field(default=0.0, ge=0.0)
    memo_cost_usd: float = Field(default=0.0, ge=0.0)
    total_cost_usd: float = Field(default=0.0, ge=0.0)


MemoCallable = Callable[[str, str, str], tuple[str, int, int]]


def _default_gemini_memo_call(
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
            response_schema=_GeminiBriefWireSchema,
        ),
    )
    raw_text = (response.text or "").strip()
    if not raw_text:
        raise ValueError("Memo model returned an empty response.")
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


def _build_memo_prompt(
    question: str,
    sql: str,
    rows: list[dict[str, Any]],
    ungrounded_tokens: list[str] | None = None,
) -> str:
    payload_rows = rows[:50]
    prompt = (
        f"Executive Question:\n{question}\n\n"
        f"Executed Read-Only SQL:\n```sql\n{sql}\n```\n\n"
        f"SQL Result Rows ({len(rows)} total, showing up to 50):\n"
        f"```json\n{json.dumps(payload_rows, indent=2)}\n```"
    )
    if ungrounded_tokens:
        prompt += (
            "\n\nCRITICAL VERIFICATION FAILURE ON PREVIOUS DRAFT:\n"
            f"The deterministic numeric verifier flagged these ungrounded figures not found in the SQL rows: {ungrounded_tokens}.\n"
            "Rewrite the JSON brief so EVERY dollar ($) and percentage (%) figure matches an exact SQL row value "
            "(remove any mental arithmetic or invented percentages)."
        )
    return prompt


def answer_revenue_question(
    question: str,
    db_path: Path = DEFAULT_DB_PATH,
    model_id: str = LLM_MODEL_ID,
    policy: GuardrailPolicy | None = None,
    sql_llm_fn: LLMCallable | None = None,
    memo_llm_fn: MemoCallable | None = None,
    nl2sql_result: NL2SQLResult | None = None,
) -> VerifiedBriefResult:
    """Run sandboxed NL2SQL, synthesize a CRO brief, and enforce numeric faithfulness with 1-shot repair."""
    pol = policy or GuardrailPolicy()
    nl2sql = nl2sql_result or run_nl2sql(
        question=question,
        db_path=db_path,
        model_id=model_id,
        policy=pol,
        llm_fn=sql_llm_fn,
    )

    if not nl2sql.succeeded or nl2sql.execution is None:
        return VerifiedBriefResult(
            question=question,
            model_id=model_id,
            final_status="SQL_FAILED",
            nl2sql=nl2sql,
            total_cost_usd=nl2sql.total_cost_usd,
        )

    caller = memo_llm_fn or _default_gemini_memo_call
    rows = nl2sql.execution.rows
    sql = nl2sql.execution.sql

    memo_ms_total = 0.0
    memo_cost_total = 0.0
    regenerated = False
    ungrounded: list[str] | None = None
    brief: ExecutiveBrief | None = None
    verification: NumericVerificationReport | None = None

    for attempt in range(2):
        prompt = _build_memo_prompt(question, sql, rows, ungrounded_tokens=ungrounded)
        t0 = time.perf_counter()
        raw_json, in_tok, out_tok = caller(MEMO_SYSTEM_PROMPT, prompt, model_id)
        memo_ms_total += (time.perf_counter() - t0) * 1000.0
        memo_cost_total += _estimate_cost(in_tok, out_tok)

        brief = ExecutiveBrief.model_validate_json(raw_json)
        verification = verify_numeric_faithfulness(
            brief.combined_text(),
            sql_rows=rows,
            question_text=question,
            policy=pol,
        )
        if verification.passed:
            break
        if attempt == 0:
            regenerated = True
            ungrounded = verification.ungrounded_tokens

    status: BriefStatus = "VERIFIED" if (verification and verification.passed) else "UNVERIFIED_WARNING"
    return VerifiedBriefResult(
        question=question,
        model_id=model_id,
        final_status=status,
        regeneration_triggered=regenerated,
        nl2sql=nl2sql,
        brief=brief,
        verification=verification,
        memo_latency_ms=round(memo_ms_total, 1),
        memo_cost_usd=round(memo_cost_total, 6),
        total_cost_usd=round(nl2sql.total_cost_usd + memo_cost_total, 6),
    )
