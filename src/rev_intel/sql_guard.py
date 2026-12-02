from __future__ import annotations
import re
import sqlite3
import time
from pathlib import Path
from typing import Any
from pydantic import BaseModel, ConfigDict, Field
from rev_intel.config import DEFAULT_DB_PATH, GuardrailPolicy
from rev_intel.db import get_connection

ALLOWED_RELATIONS: frozenset[str] = frozenset({
    "properties",
    "channels",
    "daily_inventory",
    "bookings",
    "rate_shop_snapshots",
    "v_channel_pnl",
    "v_property_kpis",
})

FORBIDDEN_KEYWORDS: frozenset[str] = frozenset({
    "insert",
    "update",
    "delete",
    "drop",
    "alter",
    "create",
    "replace",
    "truncate",
    "attach",
    "detach",
    "pragma",
    "vacuum",
    "reindex",
    "begin",
    "commit",
    "rollback",
    "savepoint",
    "release",
    "analyze",
    "explain",
    "load_extension",
})

FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset({
    "load_extension",
    "sqlite_version",
    "sqlite_source_id",
    "sqlite_compileoption_used",
    "sqlite_compileoption_get",
})


class SQLGuardError(ValueError):
    """Raised when a SQL statement violates static or runtime sandbox policies."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


class SQLExecutionResult(BaseModel):
    """Auditable result returned by the read-only SQL sandbox."""

    model_config = ConfigDict(extra="forbid")

    sql: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int = Field(ge=0)
    truncated: bool = False
    execution_ms: float = Field(ge=0.0)


def _strip_comments_and_mask_literals(sql: str) -> str:
    """Remove SQL comments and replace quoted string contents with empty quotes."""
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        # Line comment: -- ... \n
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
            continue

        # Block comment: /* ... */
        if ch == "/" and nxt == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                raise SQLGuardError("UNTERMINATED_COMMENT", "Unterminated SQL block comment.")
            i = end + 2
            out.append(" ")
            continue

        # Single-quoted string literal: '...' (with '' escape)
        if ch == "'":
            i += 1
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            else:
                raise SQLGuardError("UNTERMINATED_STRING", "Unterminated single-quoted SQL string.")
            out.append("''")
            continue

        out.append(ch)
        i += 1
    return "".join(out)


def validate_sql_static(sql: str) -> str:
    """Validate that SQL is a single read-only SELECT/WITH query and return cleaned SQL."""
    if not sql or not sql.strip():
        raise SQLGuardError("EMPTY_SQL", "SQL query cannot be empty.")

    cleaned = sql.strip()
    sanitized = _strip_comments_and_mask_literals(cleaned).strip()

    # Allow at most one trailing semicolon; reject any stacked statement
    if sanitized.endswith(";"):
        sanitized = sanitized[:-1].strip()
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    if ";" in sanitized:
        raise SQLGuardError("STACKED_QUERY", "Multiple SQL statements (stacked queries) are forbidden.")

    tokens = [t.lower() for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", sanitized)]
    if not tokens:
        raise SQLGuardError("EMPTY_SQL", "SQL query contains no executable tokens.")

    if tokens[0] not in {"select", "with"}:
        raise SQLGuardError(
            "NON_SELECT_STATEMENT",
            f"Only read-only SELECT/WITH queries are allowed (got '{tokens[0].upper()}').",
        )

    for tok in tokens:
        if tok in FORBIDDEN_KEYWORDS:
            raise SQLGuardError(
                "FORBIDDEN_KEYWORD",
                f"Forbidden SQL keyword detected: '{tok.upper()}'.",
            )
        if tok.startswith("sqlite_"):
            raise SQLGuardError(
                "SYSTEM_CATALOG_BLOCKED",
                f"Access to SQLite internal catalog/function '{tok}' is forbidden.",
            )

    return cleaned


def _sqlite_authorizer(
    action: int,
    arg1: str | None,
    arg2: str | None,
    db_name: str | None,
    trigger_name: str | None,
) -> int:
    """C-level SQLite authorizer restricting execution strictly to allowlisted read-only queries."""
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK

    if action == sqlite3.SQLITE_READ:
        if not arg1 or arg1.lower() in ALLOWED_RELATIONS:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    if action == sqlite3.SQLITE_FUNCTION:
        if arg2 and arg2.lower() in FORBIDDEN_FUNCTIONS:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    # Denies INSERT/UPDATE/DELETE/DDL/PRAGMA/ATTACH/SQLITE_RECURSIVE CTE bombs
    return sqlite3.SQLITE_DENY


def execute_safe_sql(
    sql: str,
    db_path: Path = DEFAULT_DB_PATH,
    policy: GuardrailPolicy | None = None,
    timeout_sec: float = 2.0,
) -> SQLExecutionResult:
    """Validate and execute a read-only SQL query inside the 4-layer SQLite sandbox."""
    pol = policy or GuardrailPolicy()
    cleaned_sql = validate_sql_static(sql)

    t0 = time.perf_counter()
    deadline = t0 + timeout_sec
    timed_out = False

    def _progress_check() -> int:
        nonlocal timed_out
        if time.perf_counter() > deadline:
            timed_out = True
            return 1  # Interrupt SQLite VM
        return 0

    conn = get_connection(db_path, read_only=True)
    try:
        conn.set_authorizer(_sqlite_authorizer)
        conn.set_progress_handler(_progress_check, 10_000)

        cur = conn.execute(cleaned_sql)
        columns = [desc[0] for desc in (cur.description or [])]
        fetched = cur.fetchmany(pol.max_sql_rows + 1)
        truncated = len(fetched) > pol.max_sql_rows
        rows = [dict(r) for r in fetched[: pol.max_sql_rows]]
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        return SQLExecutionResult(
            sql=cleaned_sql,
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            execution_ms=elapsed_ms,
        )
    except sqlite3.OperationalError as exc:
        if timed_out:
            raise SQLGuardError(
                "QUERY_TIMEOUT",
                f"Query exceeded {timeout_sec:.1f}s execution limit and was aborted.",
            ) from exc
        if "not authorized" in str(exc).lower():
            raise SQLGuardError(
                "AUTHORIZER_DENIED",
                f"SQLite C-level authorizer blocked query: {exc}",
            ) from exc
        raise
    except sqlite3.DatabaseError as exc:
        if "not authorized" in str(exc).lower():
            raise SQLGuardError(
                "AUTHORIZER_DENIED",
                f"SQLite C-level authorizer blocked query: {exc}",
            ) from exc
        raise
    finally:
        conn.set_progress_handler(None, 0)
        conn.set_authorizer(None)
        conn.close()
