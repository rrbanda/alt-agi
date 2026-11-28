"""SQLite WAL-mode async database with explicit schema initialization."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

import aiosqlite

logger = logging.getLogger(__name__)

_SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id    TEXT PRIMARY KEY,
    snapshot_type  TEXT NOT NULL,
    installation_id TEXT NOT NULL,
    environment    TEXT NOT NULL,
    account_ref    TEXT NOT NULL,
    strategy_id    TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    config_digest  TEXT NOT NULL,
    session_id     TEXT,
    session_date   TEXT,
    data_feed      TEXT NOT NULL,
    source_type    TEXT NOT NULL,
    quality        TEXT NOT NULL,
    content_digest TEXT NOT NULL,
    observed_at    TEXT NOT NULL,
    available_at   TEXT NOT NULL,
    recorded_at    TEXT NOT NULL,
    payload_json   TEXT NOT NULL,
    limitations_json TEXT NOT NULL DEFAULT '[]',
    source_ref     TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_snap_context ON snapshots (
    installation_id, environment, account_ref, strategy_id, strategy_version,
    config_digest, session_id, session_date, data_feed, source_type
);
CREATE INDEX IF NOT EXISTS idx_snap_type ON snapshots (snapshot_type);
CREATE INDEX IF NOT EXISTS idx_snap_recorded ON snapshots (recorded_at);
CREATE INDEX IF NOT EXISTS idx_snap_digest ON snapshots (content_digest);

CREATE TABLE IF NOT EXISTS intelligence (
    intelligence_id  TEXT PRIMARY KEY,
    producer_run_id  TEXT NOT NULL,
    skill_name       TEXT NOT NULL,
    skill_version    TEXT NOT NULL,
    model_id         TEXT NOT NULL,
    installation_id  TEXT NOT NULL,
    environment      TEXT NOT NULL,
    account_ref      TEXT NOT NULL,
    strategy_id      TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    config_digest    TEXT NOT NULL,
    session_id       TEXT,
    session_date     TEXT,
    data_feed        TEXT NOT NULL,
    source_type      TEXT NOT NULL,
    input_snapshot_ids_json TEXT NOT NULL DEFAULT '[]',
    as_of            TEXT NOT NULL,
    valid_until      TEXT NOT NULL,
    status           TEXT NOT NULL,
    evidence_json    TEXT NOT NULL DEFAULT '[]',
    findings_json    TEXT NOT NULL DEFAULT '[]',
    metrics_json     TEXT NOT NULL DEFAULT '{}',
    typed_output_json TEXT NOT NULL DEFAULT 'null',
    typed_output_type TEXT NOT NULL DEFAULT '',
    summary          TEXT NOT NULL DEFAULT '',
    limitations_json TEXT NOT NULL DEFAULT '[]',
    supersedes_id    TEXT,
    recorded_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_intel_context ON intelligence (
    installation_id, environment, account_ref, strategy_id, config_digest,
    session_id, session_date, data_feed, source_type
);
CREATE INDEX IF NOT EXISTS idx_intel_skill ON intelligence (skill_name, skill_version);
CREATE INDEX IF NOT EXISTS idx_intel_as_of ON intelligence (as_of);
CREATE INDEX IF NOT EXISTS idx_intel_valid_until ON intelligence (valid_until);
CREATE INDEX IF NOT EXISTS idx_intel_recorded ON intelligence (recorded_at);
CREATE INDEX IF NOT EXISTS idx_intel_status ON intelligence (status);

CREATE TABLE IF NOT EXISTS experiments (
    experiment_id   TEXT PRIMARY KEY,
    hypothesis      TEXT NOT NULL,
    spec_json       TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    recorded_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS experiment_results (
    result_id       TEXT PRIMARY KEY,
    experiment_id   TEXT NOT NULL REFERENCES experiments(experiment_id),
    source_type     TEXT NOT NULL,
    result_json     TEXT NOT NULL,
    recorded_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_expr_id ON experiment_results (experiment_id);

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

INSERT OR IGNORE INTO schema_version (version, applied_at) VALUES (1, datetime('now'));
"""


class Database:
    def __init__(self, path: str) -> None:
        self._path = path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self._conn = await aiosqlite.connect(self._path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(_SCHEMA)
        await self._conn.commit()
        logger.info("database connected path=%s", self._path)

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database not connected")
        return self._conn

    async def ready(self) -> bool:
        try:
            async with self.conn.execute("SELECT 1") as cur:
                return await cur.fetchone() is not None
        except Exception:
            return False


_db: Database | None = None


def get_db() -> Database:
    if _db is None:
        raise RuntimeError("Database not initialized")
    return _db


def set_db(db: Database) -> None:
    global _db
    _db = db
