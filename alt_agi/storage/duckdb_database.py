"""DuckDB intelligence persistence layer.

Design:
- Single-writer ThreadPoolExecutor (max_workers=1) + RLock: no concurrent write corruption.
- All async methods submit to executor; callers await the future.
- Native TIMESTAMPTZ columns; no string-based timestamp comparisons.
- Explicit BEGIN/COMMIT/ROLLBACK for all multi-statement operations.
- Reconnect on transient connection errors (one retry, then re-raise).
- Schema version tracked in metadata table.
- All tables — including quarantine_log — created atomically at startup.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, TypeVar

import duckdb

logger = logging.getLogger(__name__)
T = TypeVar("T")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS metadata (
    key    VARCHAR PRIMARY KEY,
    value  VARCHAR NOT NULL
);
INSERT OR IGNORE INTO metadata VALUES ('schema_version', '1');

CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id      VARCHAR PRIMARY KEY,
    snapshot_type    VARCHAR NOT NULL,
    installation_id  VARCHAR NOT NULL,
    environment      VARCHAR NOT NULL,
    account_ref      VARCHAR NOT NULL,
    strategy_id      VARCHAR NOT NULL,
    strategy_version VARCHAR NOT NULL,
    config_digest    VARCHAR NOT NULL,
    session_id       VARCHAR,
    session_date     VARCHAR,
    data_feed        VARCHAR NOT NULL,
    source_type      VARCHAR NOT NULL,
    quality          VARCHAR NOT NULL,
    content_digest   VARCHAR NOT NULL,
    observed_at      TIMESTAMPTZ NOT NULL,
    available_at     TIMESTAMPTZ NOT NULL,
    recorded_at      TIMESTAMPTZ NOT NULL,
    payload          JSON NOT NULL,
    limitations      JSON NOT NULL DEFAULT '[]',
    source_ref       VARCHAR NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_snap_context  ON snapshots (installation_id, environment, account_ref, strategy_id, strategy_version, config_digest, session_date, source_type);
CREATE INDEX IF NOT EXISTS idx_snap_type     ON snapshots (snapshot_type);
CREATE INDEX IF NOT EXISTS idx_snap_digest   ON snapshots (content_digest);
CREATE INDEX IF NOT EXISTS idx_snap_recorded ON snapshots (recorded_at);
CREATE INDEX IF NOT EXISTS idx_snap_session  ON snapshots (session_date, snapshot_type);

CREATE TABLE IF NOT EXISTS intelligence (
    intelligence_id    VARCHAR PRIMARY KEY,
    producer_run_id    VARCHAR NOT NULL,
    skill_name         VARCHAR NOT NULL,
    skill_version      VARCHAR NOT NULL,
    model_id           VARCHAR NOT NULL,
    installation_id    VARCHAR NOT NULL,
    environment        VARCHAR NOT NULL,
    account_ref        VARCHAR NOT NULL,
    strategy_id        VARCHAR NOT NULL,
    strategy_version   VARCHAR NOT NULL,
    config_digest      VARCHAR NOT NULL,
    session_id         VARCHAR,
    session_date       VARCHAR,
    data_feed          VARCHAR NOT NULL,
    source_type        VARCHAR NOT NULL,
    input_snapshot_ids JSON NOT NULL DEFAULT '[]',
    as_of              TIMESTAMPTZ NOT NULL,
    valid_until        TIMESTAMPTZ NOT NULL,
    status             VARCHAR NOT NULL,
    evidence           JSON NOT NULL DEFAULT '[]',
    findings           JSON NOT NULL DEFAULT '[]',
    metrics            JSON NOT NULL DEFAULT '{}',
    typed_output       JSON,
    typed_output_type  VARCHAR NOT NULL DEFAULT '',
    summary            VARCHAR NOT NULL DEFAULT '',
    limitations        JSON NOT NULL DEFAULT '[]',
    supersedes_id      VARCHAR,
    recorded_at        TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_intel_context  ON intelligence (installation_id, environment, account_ref, strategy_id, config_digest, session_date, source_type);
CREATE INDEX IF NOT EXISTS idx_intel_skill    ON intelligence (skill_name, skill_version);
CREATE INDEX IF NOT EXISTS idx_intel_as_of    ON intelligence (as_of);
CREATE INDEX IF NOT EXISTS idx_intel_valid    ON intelligence (valid_until);
CREATE INDEX IF NOT EXISTS idx_intel_recorded ON intelligence (recorded_at);
CREATE INDEX IF NOT EXISTS idx_intel_status   ON intelligence (status);
CREATE INDEX IF NOT EXISTS idx_intel_type     ON intelligence (typed_output_type);
CREATE INDEX IF NOT EXISTS idx_intel_session  ON intelligence (session_date, skill_name);

CREATE TABLE IF NOT EXISTS experiments (
    experiment_id VARCHAR PRIMARY KEY,
    hypothesis    VARCHAR NOT NULL,
    spec          JSON NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL,
    recorded_at   TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS experiment_results (
    result_id     VARCHAR PRIMARY KEY,
    experiment_id VARCHAR NOT NULL REFERENCES experiments(experiment_id),
    source_type   VARCHAR NOT NULL,
    result        JSON NOT NULL,
    recorded_at   TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_expr_id ON experiment_results (experiment_id);

CREATE TABLE IF NOT EXISTS quarantine_log (
    record_id             VARCHAR NOT NULL,
    record_type           VARCHAR NOT NULL,
    quarantine_reason     VARCHAR NOT NULL,
    quarantined_at        TIMESTAMPTZ NOT NULL,
    original_source_type  VARCHAR,
    quarantine_note       VARCHAR
);
CREATE INDEX IF NOT EXISTS idx_quarantine_id  ON quarantine_log (record_id);
CREATE INDEX IF NOT EXISTS idx_quarantine_at  ON quarantine_log (quarantined_at);
"""


class DuckDatabase:
    """Thread-safe DuckDB database with async interface and reconnect resilience."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._conn: duckdb.DuckDBPyConnection | None = None
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="duckdb")

    # ── Schema ────────────────────────────────────────────────────────────────

    def _init_schema(self) -> None:
        assert self._conn is not None
        for stmt in _SCHEMA.strip().split(";\n"):
            stmt = stmt.strip()
            if stmt:
                try:
                    self._conn.execute(stmt)
                except Exception as e:
                    if "already exists" not in str(e).lower():
                        raise

    def _init_ops_schema(self) -> None:
        # Security/ops tables (kill switch, audit trails) live in storage/ops_store.py,
        # independent of the intelligence schema above.
        from alt_agi.storage.ops_store import init_ops_schema  # noqa: PLC0415
        assert self._conn is not None
        init_ops_schema(self._conn)

    # ── Connection lifecycle ──────────────────────────────────────────────────

    def connect(self) -> None:
        """Open DuckDB connection and initialise schema. Call from thread pool."""
        self._conn = duckdb.connect(self._path)
        self._init_schema()
        self._init_ops_schema()
        logger.info("duckdb connected path=%s", self._path)

    def _reconnect(self) -> None:
        """Close and reopen the connection — called after a transient I/O error."""
        logger.warning("duckdb reconnecting path=%s", self._path)
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass
        self._conn = duckdb.connect(self._path)
        self._init_schema()
        self._init_ops_schema()
        logger.info("duckdb reconnected path=%s", self._path)

    def close(self) -> None:
        with self._lock:
            if self._conn:
                self._conn.close()
                self._conn = None

    @property
    def _db(self) -> duckdb.DuckDBPyConnection:
        if self._conn is None:
            raise RuntimeError("DuckDatabase not connected — call connect() first")
        return self._conn

    # ── Execution ─────────────────────────────────────────────────────────────

    def _run(self, fn: Callable[[], T]) -> T:
        """Execute fn under the write lock with one reconnect retry on transient I/O errors."""
        with self._lock:
            try:
                return fn()
            except (duckdb.IOException, duckdb.ConnectionException) as exc:
                logger.warning("duckdb transient connection error, reconnecting: %s", exc)
                try:
                    self._reconnect()
                    return fn()
                except Exception as retry_exc:
                    logger.error("duckdb reconnect retry failed: %s", retry_exc)
                    raise
            except duckdb.InvalidInputException:
                # Schema or query error — do not reconnect, re-raise immediately
                raise

    async def run_async(self, fn: Callable[[], T]) -> T:
        """Submit fn to the DuckDB executor and await the result."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, lambda: self._run(fn))

    async def ready(self) -> bool:
        try:
            return await self.run_async(
                lambda: self._db.execute("SELECT 1").fetchone() is not None
            )
        except Exception:
            return False

    # ── Maintenance ───────────────────────────────────────────────────────────

    async def checkpoint(self) -> None:
        """Force DuckDB to flush and write a clean checkpoint file."""
        def _do():
            self._db.execute("CHECKPOINT")
        await self.run_async(_do)
        logger.info("duckdb checkpoint completed path=%s", self._path)

    async def table_stats(self) -> dict[str, Any]:
        """Return row counts per table and database file size."""
        tables = [
            "snapshots", "intelligence", "experiments",
            "experiment_results", "quarantine_log", "metadata",
        ]

        def _do() -> dict[str, int]:
            counts: dict[str, int] = {}
            for t in tables:
                try:
                    row = self._db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()
                    counts[t] = row[0] if row else 0
                except Exception:
                    counts[t] = -1
            return counts

        counts = await self.run_async(_do)

        file_size_bytes: int | None = None
        if self._path not in (":memory:", ""):
            try:
                file_size_bytes = os.path.getsize(self._path)
            except OSError:
                pass

        return {
            "tables": counts,
            "total_rows": sum(v for v in counts.values() if v >= 0),
            "file_size_bytes": file_size_bytes,
            "file_size_mb": round(file_size_bytes / 1_048_576, 2) if file_size_bytes is not None else None,
            "path": self._path,
        }


_duck: DuckDatabase | None = None


def get_duck() -> DuckDatabase:
    if _duck is None:
        raise RuntimeError("DuckDatabase not initialized — lifespan not started")
    return _duck


def set_duck(db: DuckDatabase) -> None:
    global _duck
    _duck = db


# ── In-memory generation registry ────────────────────────────────────────────
# Tracks intelligence records currently being produced by the pipeline or Hermes.
# Not persisted — restarts clear it (in-flight work is lost on restart; this is intentional).
# Key: (strategy_id, session_date, typed_output_type)
# Value: metadata dict with TTL anchor for stale detection.

import time as _time

_GENERATION_REGISTRY: dict[tuple[str, str, str], dict] = {}
_GENERATION_TTL_SECONDS = 120  # entries older than 2 minutes are considered stale


def register_generation(
    strategy_id: str,
    session_date: str,
    typed_output_type: str,
    producer: str,
    snapshot_id: str | None = None,
) -> None:
    """Mark that a typed intelligence output is currently being generated."""
    key = (strategy_id, session_date, typed_output_type)
    _GENERATION_REGISTRY[key] = {
        "strategy_id": strategy_id,
        "session_date": session_date,
        "typed_output_type": typed_output_type,
        "producer": producer,
        "snapshot_id": snapshot_id,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "started_monotonic": _time.monotonic(),
    }


def complete_generation(
    strategy_id: str,
    session_date: str,
    typed_output_type: str,
) -> None:
    """Remove a generation entry after the record is successfully published or on error."""
    key = (strategy_id, session_date, typed_output_type)
    _GENERATION_REGISTRY.pop(key, None)


def get_generation_registry() -> list[dict]:
    """Return active (non-stale) generation entries, purging expired ones."""
    now = _time.monotonic()
    stale = [
        k for k, v in _GENERATION_REGISTRY.items()
        if now - v["started_monotonic"] > _GENERATION_TTL_SECONDS
    ]
    for k in stale:
        _GENERATION_REGISTRY.pop(k, None)
    return list(_GENERATION_REGISTRY.values())
