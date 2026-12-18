"""extractor_runs — provenance store for every LLM/decision-model extraction.

Schema migration 6 (registered in storage/duckdb_database.MIGRATIONS; formerly alt_agi/extractors/store.py). Rows are
append-only: same run_id + same content is idempotent, same run_id + different
content raises ConflictError (HTTP 409). ``created_at`` is server-assigned.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, UTC
from typing import Any, cast

import duckdb

from alt_agi.contracts.errors import Conflict

EXTRACTOR_RUNS_DDL = [
    """
    CREATE TABLE IF NOT EXISTS extractor_runs (
        run_id           VARCHAR PRIMARY KEY,
        task             VARCHAR NOT NULL,
        task_version     VARCHAR NOT NULL,
        prompt_sha256    VARCHAR NOT NULL,
        model            VARCHAR NOT NULL,
        provider         VARCHAR NOT NULL,
        params           JSON NOT NULL,
        input_digest     VARCHAR NOT NULL,
        input            JSON NOT NULL,
        raw_response     VARCHAR,
        parsed           JSON,
        valid            BOOLEAN NOT NULL,
        error            VARCHAR,
        latency_ms       INTEGER,
        created_at       TIMESTAMPTZ NOT NULL,
        intelligence_id  VARCHAR,
        content_digest   VARCHAR NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_xruns_created ON extractor_runs (created_at)",
    "CREATE INDEX IF NOT EXISTS idx_xruns_task_prompt ON extractor_runs (task, prompt_sha256)",
    "CREATE INDEX IF NOT EXISTS idx_xruns_intel ON extractor_runs (intelligence_id)",
]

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


def migration_6_extractor_runs(conn: duckdb.DuckDBPyConnection) -> None:
    for stmt in EXTRACTOR_RUNS_DDL:
        conn.execute(stmt)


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
    for c, v in zip(cols, values):
        if c in _JSON_COLS and isinstance(v, str):
            v = json.loads(v)
        elif isinstance(v, datetime):
            v = v.astimezone(UTC).isoformat()
        out[c] = v
    return out


def list_runs_sync(
    conn: duckdb.DuckDBPyConnection,
    *,
    task: str | None = None,
    task_version: str | None = None,
    prompt_sha256: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    valid: bool | None = None,
    intelligence_id: str | None = None,
    input_digest: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    include_payload: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    where: list[str] = []
    args: list[Any] = []
    for col, val in (
        ("task", task),
        ("task_version", task_version),
        ("prompt_sha256", prompt_sha256),
        ("model", model),
        ("provider", provider),
        ("intelligence_id", intelligence_id),
        ("input_digest", input_digest),
    ):
        if val is not None:
            where.append(f"{col} = ?")
            args.append(val)
    if valid is not None:
        where.append("valid = ?")
        args.append(valid)
    if since is not None:
        where.append("created_at >= ?")
        args.append(since)
    if until is not None:
        where.append("created_at < ?")
        args.append(until)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    cols = [c for c in _COLUMNS if include_payload or c not in _HEAVY]
    # S608: column names from internal constants; values bound.
    total = cast(tuple, conn.execute(f"SELECT COUNT(*) FROM extractor_runs{clause}", args).fetchone())[0]  # noqa: S608
    # S608: column names from internal constants; values bound.
    rows = conn.execute(
        f"SELECT {', '.join(cols)} FROM extractor_runs{clause} ORDER BY created_at DESC, run_id LIMIT ? OFFSET ?",  # noqa: S608
        args + [limit, offset],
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

    async def list(self, **filters: Any) -> tuple[list[dict[str, Any]], int]:
        return await self._db.run_async(lambda: list_runs_sync(self._db._db, **filters))

    async def get(self, run_id: str) -> dict[str, Any] | None:
        return await self._db.run_async(lambda: get_run_sync(self._db._db, run_id))
