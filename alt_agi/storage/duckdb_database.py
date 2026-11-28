"""DuckDB intelligence persistence layer.

Design principles:
- DuckDB runs in a single-writer ThreadPoolExecutor (off the async event loop).
- All async methods submit work to the executor; callers await the future.
- Native TIMESTAMPTZ columns; no string-based timestamp comparisons.
- Atomic transactions via explicit BEGIN/COMMIT.
- Schema version tracked in metadata table.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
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

CREATE INDEX IF NOT EXISTS idx_snap_context ON snapshots (
    installation_id, environment, account_ref,
    strategy_id, strategy_version, config_digest,
    session_date, source_type
);
CREATE INDEX IF NOT EXISTS idx_snap_type    ON snapshots (snapshot_type);
CREATE INDEX IF NOT EXISTS idx_snap_digest  ON snapshots (content_digest);
CREATE INDEX IF NOT EXISTS idx_snap_recorded ON snapshots (recorded_at);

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

CREATE INDEX IF NOT EXISTS idx_intel_context  ON intelligence (
    installation_id, environment, account_ref,
    strategy_id, config_digest, session_date, source_type
);
CREATE INDEX IF NOT EXISTS idx_intel_skill    ON intelligence (skill_name, skill_version);
CREATE INDEX IF NOT EXISTS idx_intel_as_of    ON intelligence (as_of);
CREATE INDEX IF NOT EXISTS idx_intel_valid    ON intelligence (valid_until);
CREATE INDEX IF NOT EXISTS idx_intel_recorded ON intelligence (recorded_at);
CREATE INDEX IF NOT EXISTS idx_intel_status   ON intelligence (status);
CREATE INDEX IF NOT EXISTS idx_intel_type     ON intelligence (typed_output_type);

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
"""


class DuckDatabase:
    """Thread-safe DuckDB database with async interface."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._conn: duckdb.DuckDBPyConnection | None = None
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="duckdb")

    def _init_schema(self) -> None:
        assert self._conn is not None
        # DuckDB doesn't support multi-statement strings directly in all versions
        for stmt in _SCHEMA.strip().split(";\n"):
            stmt = stmt.strip()
            if stmt:
                try:
                    self._conn.execute(stmt)
                except Exception as e:
                    # Ignore "already exists" for idempotent DDL
                    if "already exists" not in str(e).lower():
                        raise

    def connect(self) -> None:
        """Open DuckDB connection and initialize schema (call from thread pool)."""
        self._conn = duckdb.connect(self._path)
        self._init_schema()
        logger.info("duckdb connected path=%s", self._path)

    def close(self) -> None:
        with self._lock:
            if self._conn:
                self._conn.close()
                self._conn = None

    @property
    def _db(self) -> duckdb.DuckDBPyConnection:
        if self._conn is None:
            raise RuntimeError("DuckDatabase not connected")
        return self._conn

    def _run(self, fn: Callable[[], T]) -> T:
        """Execute fn under the write lock (single-writer DuckDB)."""
        with self._lock:
            return fn()

    async def run_async(self, fn: Callable[[], T]) -> T:
        """Submit fn to the DuckDB executor and await the result."""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(self._executor, lambda: self._run(fn))

    async def ready(self) -> bool:
        try:
            return await self.run_async(lambda: self._db.execute("SELECT 1").fetchone() is not None)
        except Exception:
            return False


_duck: DuckDatabase | None = None


def get_duck() -> DuckDatabase:
    if _duck is None:
        raise RuntimeError("DuckDatabase not initialized")
    return _duck


def set_duck(db: DuckDatabase) -> None:
    global _duck
    _duck = db

_QUARANTINE_SCHEMA = """
CREATE TABLE IF NOT EXISTS quarantine_log (
    record_id        VARCHAR NOT NULL,
    record_type      VARCHAR NOT NULL,
    quarantine_reason VARCHAR NOT NULL,
    quarantined_at   TIMESTAMPTZ NOT NULL,
    original_source_type VARCHAR,
    quarantine_note  VARCHAR
);
CREATE INDEX IF NOT EXISTS idx_quarantine_id ON quarantine_log (record_id);
"""


async def add_quarantine_schema(db: "DuckDatabase") -> None:
    """Add quarantine log table if not present."""
    def _do():
        for stmt in _QUARANTINE_SCHEMA.strip().split(";\n"):
            stmt = stmt.strip()
            if stmt:
                try:
                    db._db.execute(stmt)
                except Exception:
                    pass
    await db.run_async(_do)
