"""Shared repository plumbing: the conflict error, the server clock, row conversion and
the transaction helpers every repository uses (one copy of the BEGIN / COMMIT /
ROLLBACK pattern)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, UTC
from typing import Any

import duckdb

from alt_agi.contracts.errors import Conflict
import contextlib


class ConflictError(Conflict):
    """Raised when a record with the same ID but different content already exists.

    A domain ``Conflict``: an uncaught one becomes HTTP 409 ``{"detail": str(exc)}``
    (alt_agi.api.errors)."""

    def __init__(self, record_id: str, message: str | None = None):
        self.record_id = record_id
        super().__init__(detail=message or f"Conflicting record identity: {record_id}")


def now_utc() -> datetime:
    """Server clock for ``recorded_at`` and purge cutoffs (tests patch this one function)."""
    return datetime.now(UTC)


def ts(dt_or_str: Any) -> datetime:
    """Parse timestamp to UTC datetime. Accepts datetime or ISO string."""
    if isinstance(dt_or_str, datetime):
        return dt_or_str.astimezone(UTC)
    if isinstance(dt_or_str, str):
        s = dt_or_str.replace("Z", "+00:00")
        return datetime.fromisoformat(s).astimezone(UTC)
    raise ValueError(f"Cannot parse timestamp: {dt_or_str!r}")


def row_to_dict(row: Any, columns: list[str]) -> dict[str, Any]:
    """Convert DuckDB row tuple to dict, serializing datetime to ISO."""
    result = {}
    for col, val in zip(columns, row, strict=False):
        if isinstance(val, datetime):
            result[col] = val.isoformat()
        elif isinstance(val, str):
            # Try to parse JSON strings back to objects for JSON columns
            result[col] = val
        else:
            result[col] = val
    return result


# S608: column names from internal constants; values bound.
def insert_sql(table: str, cols: list[str]) -> str:
    """``INSERT INTO table (cols) VALUES (?, ...)`` — ``table`` / ``cols`` are internal constants."""
    return f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})"  # noqa: S608


def rollback_quietly(conn: duckdb.DuckDBPyConnection) -> None:
    with contextlib.suppress(Exception):
        conn.execute("ROLLBACK")


def in_transaction(conn: duckdb.DuckDBPyConnection, fn: Callable[[], Any]) -> Any:
    """Run ``fn`` inside BEGIN / COMMIT; ROLLBACK (best effort) and re-raise on any error."""
    conn.execute("BEGIN")
    try:
        result = fn()
        conn.execute("COMMIT")
        return result
    except Exception:
        rollback_quietly(conn)
        raise


def insert_once(
    conn: duckdb.DuckDBPyConnection,
    *,
    lookup: tuple[str, str],
    is_same: Callable[[Any], bool],
    conflict: Callable[[], ConflictError],
    insert: Callable[[], None],
) -> str:
    """Idempotent insert in one transaction: ``lookup`` = (SQL with one ``?``, key) reads the
    stored digest; same content → ``"exists"``, different → ``conflict()`` is raised, absent →
    ``insert()`` runs and ``"created"`` is returned."""
    existing_sql, key = lookup
    conn.execute("BEGIN")
    try:
        existing = conn.execute(existing_sql, [key]).fetchone()
        if existing:
            conn.execute("ROLLBACK")
            if is_same(existing[0]):
                return "exists"
            raise conflict()
        insert()
        conn.execute("COMMIT")
        return "created"
    except ConflictError:
        raise
    except Exception:
        rollback_quietly(conn)
        raise


def context_from(d: dict[str, Any]) -> dict[str, Any]:
    """Pop the scope columns of a snapshot / intelligence row into its canonical ``context``."""
    d["context"] = {
        "installation_id": d.pop("installation_id"),
        "environment": d.pop("environment"),
        "account_ref": d.pop("account_ref"),
        "strategy_id": d.pop("strategy_id"),
        "strategy_version": d.pop("strategy_version"),
        "config_digest": d.pop("config_digest"),
        "session_id": d.pop("session_id"),
        "session_date": d.pop("session_date"),
        "data_feed": d.pop("data_feed"),
        "source_type": d.pop("source_type"),
    }
    return d


def parse_json_fields(d: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    """Decode the JSON-string columns ``fields`` in place (left as-is when not valid JSON)."""
    for f in fields:
        if isinstance(d.get(f), str):
            with contextlib.suppress(Exception):
                d[f] = json.loads(d[f])
    return d


def iso_or_str(value: Any) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value)
