from __future__ import annotations
import re
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field
from rev_intel.config import GuardrailPolicy

ClaimKind = Literal["currency", "percent"]
MatchSource = Literal["sql_row", "question_context", "ungrounded"]

_CURRENCY_RE = re.compile(
    r"(?<!\w)([+-])?\s*\$\s*([+-])?\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*([kKmMbB])?(?!\w)"
)
_PERCENT_RE = re.compile(
    r"(?<!\w)([+-])?\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*(?:%|pp\b)"
)
_UNIT_MULT = {"k": 1_000.0, "m": 1_000_000.0, "b": 1_000_000_000.0}
_RATE_COL_HINTS = ("rate", "ratio", "pct", "share", "margin", "occ")


class ExtractedClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_text: str
    kind: ClaimKind
    value: float
    grounded: bool
    matched_source: MatchSource
    matched_column: str = ""
    matched_value: float | None = None
    rel_error: float | None = None


class NumericVerificationReport(BaseModel):
    """Deterministic faithfulness audit for every currency and percentage claim in prose."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    total_claims: int = Field(ge=0)
    grounded_claims: int = Field(ge=0)
    ungrounded_claims: int = Field(ge=0)
    faithfulness_score: float = Field(ge=0.0, le=1.0)
    ungrounded_tokens: list[str]
    claims: list[ExtractedClaim]


def extract_financial_claims(text: str) -> list[tuple[str, ClaimKind, float]]:
    """Extract currency ($...) and percentage (...% / ... pp) numeric claims in appearance order."""
    found: list[tuple[int, str, ClaimKind, float]] = []

    for m in _CURRENCY_RE.finditer(text):
        sign = m.group(1) or m.group(2) or ""
        whole = m.group(3).replace(",", "")
        frac = f".{m.group(4)}" if m.group(4) else ""
        unit = (m.group(5) or "").lower()
        val = float(f"{whole}{frac}") * _UNIT_MULT.get(unit, 1.0)
        if sign == "-":
            val = -val
        found.append((m.start(), m.group(0).strip(), "currency", val))

    for m in _PERCENT_RE.finditer(text):
        sign = m.group(1) or ""
        whole = m.group(2).replace(",", "")
        frac = f".{m.group(3)}" if m.group(3) else ""
        val = float(f"{whole}{frac}")
        if sign == "-":
            val = -val
        found.append((m.start(), m.group(0).strip(), "percent", val))

    found.sort(key=lambda item: item[0])
    return [(raw, kind, val) for _, raw, kind, val in found]


def _collect_sql_references(rows: list[dict[str, Any]]) -> list[tuple[str, float]]:
    refs: list[tuple[str, float]] = []
    for row in rows:
        for col, val in row.items():
            if isinstance(val, bool) or val is None:
                continue
            if isinstance(val, (int, float)):
                refs.append((str(col), float(val)))
    return refs


def _is_close_signed(claim_val: float, ref_val: float, rel_tol: float, abs_tol: float) -> tuple[bool, float]:
    # Never let opposite signs match (e.g., +$500 cannot match -$500)
    if (claim_val < -abs_tol and ref_val > abs_tol) or (claim_val > abs_tol and ref_val < -abs_tol):
        return False, float("inf")
    diff = abs(claim_val - ref_val)
    scale = max(abs(ref_val), 1e-9)
    rel_err = diff / scale if abs(ref_val) > abs_tol else diff
    allowed = max(abs_tol, rel_tol * abs(ref_val))
    return diff <= allowed, round(rel_err, 6)


def verify_numeric_faithfulness(
    text: str,
    sql_rows: list[dict[str, Any]],
    question_text: str = "",
    policy: GuardrailPolicy | None = None,
    abs_tol: float = 0.05,
) -> NumericVerificationReport:
    """Verify every financial number in prose against exact SQL result rows (and question context)."""
    pol = policy or GuardrailPolicy()
    rel_tol = pol.numeric_tolerance_rel

    sql_refs = _collect_sql_references(sql_rows)
    question_claims = extract_financial_claims(question_text) if question_text else []
    claims_raw = extract_financial_claims(text)

    verified: list[ExtractedClaim] = []
    for raw_text, kind, val in claims_raw:
        best_match: tuple[MatchSource, str, float, float] | None = None

        # 1. Primary check: exact SQL rows
        for col, ref in sql_refs:
            candidates = [ref]
            col_lower = col.lower()
            # Allow 0..1 SQL rates (e.g., commission_rate=0.17) to match 17.0% in prose
            if kind == "percent" and -1.0 <= ref <= 1.0 and any(h in col_lower for h in _RATE_COL_HINTS):
                candidates.append(ref * 100.0)

            for cand in candidates:
                ok, rel_err = _is_close_signed(val, cand, rel_tol=rel_tol, abs_tol=abs_tol)
                if ok and (best_match is None or rel_err < best_match[3]):
                    best_match = ("sql_row", col, cand, rel_err)

        # 2. Secondary check: thresholds echoed directly from the user's question (e.g., "> 30%")
        if best_match is None:
            for q_raw, q_kind, q_val in question_claims:
                if q_kind != kind:
                    continue
                ok, rel_err = _is_close_signed(val, q_val, rel_tol=rel_tol, abs_tol=abs_tol)
                if ok and (best_match is None or rel_err < best_match[3]):
                    best_match = ("question_context", f"question:{q_raw}", q_val, rel_err)

        if best_match is not None:
            src, col, mval, rerr = best_match
            verified.append(
                ExtractedClaim(
                    raw_text=raw_text,
                    kind=kind,
                    value=val,
                    grounded=True,
                    matched_source=src,
                    matched_column=col,
                    matched_value=round(mval, 4),
                    rel_error=rerr,
                )
            )
        else:
            verified.append(
                ExtractedClaim(
                    raw_text=raw_text,
                    kind=kind,
                    value=val,
                    grounded=False,
                    matched_source="ungrounded",
                )
            )

    total = len(verified)
    grounded_n = sum(1 for c in verified if c.grounded)
    ungrounded = [c.raw_text for c in verified if not c.grounded]
    score = round(grounded_n / total, 4) if total > 0 else 1.0

    return NumericVerificationReport(
        passed=(len(ungrounded) == 0),
        total_claims=total,
        grounded_claims=grounded_n,
        ungrounded_claims=len(ungrounded),
        faithfulness_score=score,
        ungrounded_tokens=ungrounded,
        claims=verified,
    )
