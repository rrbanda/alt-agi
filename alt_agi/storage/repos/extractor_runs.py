"""extractor_runs — provenance store for every LLM/decision-model extraction.

Table: storage/migrations/m0006_extractor_runs.py (formerly alt_agi/extractors/store.py). Rows are
append-only: same run_id + same content is idempotent, same run_id + different
content raises ConflictError (HTTP 409). ``created_at`` is server-assigned.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Any, cast

import duckdb

from alt_agi.contracts.errors import Conflict

_JSON_COLS = ("params", "input", "parsed")
_COLUMNS = (
    "run_id",
    "task",
    "task_version",
    "prompt_sha256",
    "model",
    "provider",
    "params",
    "input_digest",
    "input",
    "raw_response",
    "parsed",
    "valid",
    "error",
    "latency_ms",
    "created_at",
    "intelligence_id",
)
_HEAVY = ("input", "raw_response", "params")


class ExtractorRunConflict(Conflict):
    """Same run_id, different content: uncaught it becomes HTTP 409 (alt_agi.api.errors)."""


def _digest(row: dict[str, Any]) -> str:
    body = {k: row.get(k) for k in _COLUMNS if k != "created_at"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def insert_run_sync(conn: duckdb.DuckDBPyConnection, row: dict[str, Any]) -> str:
    """Insert one run. Returns "created" or "exists"; raises ExtractorRunConflict."""
    digest = _digest(row)
    existing = conn.execute("SELECT content_digest FROM extractor_runs WHERE run_id = ?", [row["run_id"]]).fetchone()
    if existing:
        if existing[0] == digest:
            return "exists"
        raise ExtractorRunConflict(f"run_id {row['run_id']!r} already recorded with different content")
    conn.execute(
        """INSERT INTO extractor_runs (run_id, task, task_version, prompt_sha256, model, provider,
           params, input_digest, input, raw_response, parsed, valid, error, latency_ms,
           created_at, intelligence_id, content_digest)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [
            row["run_id"],
            row["task"],
            row["task_version"],
            row["prompt_sha256"],
            row["model"],
            row["provider"],
            json.dumps(row.get("params") or {}, default=str),
            row["input_digest"],
            json.dumps(row.get("input") or {}, default=str),
            row.get("raw_response"),
            json.dumps(row["parsed"], default=str) if row.get("parsed") is not None else None,
            bool(row["valid"]),
            row.get("error"),
            row.get("latency_ms"),
            datetime.now(UTC),
            row.get("intelligence_id"),
            digest,
        ],
    )
    return "created"


def _row_to_dict(cols: list[str], values: tuple) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for c, v in zip(cols, values, strict=False):
        if c in _JSON_COLS and isinstance(v, str):
            v = json.loads(v)
        elif isinstance(v, datetime):
            v = v.astimezone(UTC).isoformat()
        out[c] = v
    return out


@dataclass(frozen=True)
class ExtractorRunFilter:
    """Filters of ``list_runs_sync`` (equality on the id-like columns, a created_at window)."""

    task: str | None = None
    task_version: str | None = None
    prompt_sha256: str | None = None
    model: str | None = None
    provider: str | None = None
    valid: bool | None = None
    intelligence_id: str | None = None
    input_digest: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    include_payload: bool = False
    limit: int = 100
    offset: int = 0

    def where(self) -> tuple[str, list[Any]]:
        where: list[str] = []
        args: list[Any] = []
        for col, val in (
            ("task", self.task),
            ("task_version", self.task_version),
            ("prompt_sha256", self.prompt_sha256),
            ("model", self.model),
            ("provider", self.provider),
            ("intelligence_id", self.intelligence_id),
            ("input_digest", self.input_digest),
            ("valid", self.valid),
        ):
            if val is not None:
                where.append(f"{col} = ?")
                args.append(val)
        for sql, bound in (("created_at >= ?", self.since), ("created_at < ?", self.until)):
            if bound is not None:
                where.append(sql)
                args.append(bound)
        return (" WHERE " + " AND ".join(where)) if where else "", args


def list_runs_sync(
    conn: duckdb.DuckDBPyConnection, query: ExtractorRunFilter | None = None, /, **filters: Any
) -> tuple[list[dict[str, Any]], int]:
    """(page of runs, total) for an ``ExtractorRunFilter`` (or its fields as keywords)."""
    q = query if query is not None else ExtractorRunFilter(**filters)
    clause, args = q.where()
    cols = [c for c in _COLUMNS if q.include_payload or c not in _HEAVY]
    # S608: column names from internal constants; values bound.
    total = cast(tuple, conn.execute(f"SELECT COUNT(*) FROM extractor_runs{clause}", args).fetchone())[0]  # noqa: S608
    # S608: column names from internal constants; values bound.
    rows = conn.execute(
        f"SELECT {', '.join(cols)} FROM extractor_runs{clause} ORDER BY created_at DESC, run_id LIMIT ? OFFSET ?",  # noqa: S608
        args + [q.limit, q.offset],
    ).fetchall()
    return [_row_to_dict(cols, r) for r in rows], total


def get_run_sync(conn: duckdb.DuckDBPyConnection, run_id: str) -> dict[str, Any] | None:
    cols = list(_COLUMNS)
    # S608: column names from internal constants; values bound.
    row = conn.execute(f"SELECT {', '.join(cols)} FROM extractor_runs WHERE run_id = ?", [run_id]).fetchone()  # noqa: S608
    return _row_to_dict(cols, row) if row else None


class ExtractorRunRepo:
    """Async wrapper running on the DuckDatabase single-writer executor."""

    def __init__(self, db: Any) -> None:
        self._db = db

    async def insert(self, row: dict[str, Any]) -> str:
        return await self._db.run_async(lambda: insert_run_sync(self._db._db, row))

    async def list(
        self, query: ExtractorRunFilter | None = None, /, **filters: Any
    ) -> tuple[list[dict[str, Any]], int]:
        q = query if query is not None else ExtractorRunFilter(**filters)
        return await self._db.run_async(lambda: list_runs_sync(self._db._db, q))

    async def get(self, run_id: str) -> dict[str, Any] | None:
        return await self._db.run_async(lambda: get_run_sync(self._db._db, run_id))
