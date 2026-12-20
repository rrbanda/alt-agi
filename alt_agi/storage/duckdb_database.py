"""DuckDB intelligence persistence layer.

Design:
- Single-writer ThreadPoolExecutor (max_workers=1) + RLock: no concurrent write corruption.
- All async methods submit to executor; callers await the future.
- Native TIMESTAMPTZ columns; no string-based timestamp comparisons.
- Explicit BEGIN/COMMIT/ROLLBACK for all multi-statement operations.
- Reconnect on transient connection errors (one retry, then re-raise).
- Schema version tracked in metadata.schema_version; ordered, idempotent
  migrations (``MIGRATIONS``, one frozen module each in ``storage/migrations``) upgrade
  an existing file in place at connect.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, UTC
import os
import threading
import time as _time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar
from collections.abc import Callable

import duckdb

from alt_agi.runtime import get_runtime
from alt_agi.storage import migrations as _migrations
from alt_agi.storage.migrations import BASE_SCHEMA
import contextlib

logger = logging.getLogger(__name__)
T = TypeVar("T")

# Version-1 base schema (frozen in storage/migrations/m0001_base_schema.py). Never edit:
# schema changes are new modules in storage/migrations so existing production files are
# upgraded in place.
_SCHEMA = BASE_SCHEMA


def backfill_digests(conn: duckdb.DuckDBPyConnection) -> None:
    """Compute content digests for rows that do not have one yet (idempotent).

    Used by migration 2 and by out-of-band loaders (migrate_sqlite) that insert
    rows without going through the repositories.
    """
    from alt_agi.storage.digests import (  # noqa: PLC0415
        experiment_digest,
        experiment_result_digest,
        intelligence_digest,
        resolve_snapshot_digests,
    )

    cur = conn.execute("SELECT * FROM intelligence WHERE content_digest IS NULL")
    cols = [d[0] for d in cur.description]
    for r in cur.fetchall():
        row = dict(zip(cols, r, strict=False))
        conn.execute(
            "UPDATE intelligence SET content_digest=? WHERE intelligence_id=?",
            [intelligence_digest(row), row["intelligence_id"]],
        )

    cur = conn.execute("SELECT * FROM snapshots WHERE canonical_digest IS NULL")
    cols = [d[0] for d in cur.description]
    for r in cur.fetchall():
        row = dict(zip(cols, r, strict=False))
        canonical, content = resolve_snapshot_digests(row, row.get("content_digest"))
        conn.execute(
            "UPDATE snapshots SET canonical_digest=?, content_digest=? WHERE snapshot_id=?",
            [canonical, content, row["snapshot_id"]],
        )

    for exp_id, spec in conn.execute(
        "SELECT experiment_id, spec FROM experiments WHERE content_digest IS NULL"
    ).fetchall():
        conn.execute(
            "UPDATE experiments SET content_digest=? WHERE experiment_id=?",
            [experiment_digest(spec), exp_id],
        )
    for res_id, exp_id, result in conn.execute(
        "SELECT result_id, experiment_id, result FROM experiment_results WHERE content_digest IS NULL"
    ).fetchall():
        conn.execute(
            "UPDATE experiment_results SET content_digest=? WHERE result_id=?",
            [experiment_result_digest(exp_id, result), res_id],
        )


# Post-session snapshot types whose payload ``session_date`` names the session they
# describe. Only these get an inferred session_date (POST /v1/snapshots, backend import,
# migration 11); every other type (CANDIDATES, MARKET, UNIVERSE, …) keeps exactly the
# context the producer sent.
SESSION_DATE_INFERRED_TYPES = frozenset({"TRADE_OUTCOME", "EXECUTIONS", "PERFORMANCE"})

# metadata key: the instant snapshots.produced_by appeared (migration 17).
SNAPSHOT_PRODUCED_BY_SINCE_KEY = "snapshots_produced_by_since"

# Ordered (version, description, fn) — one frozen module per migration in
# storage/migrations (apply_schema reads this module attribute).
MIGRATIONS: list[tuple[int, str, Callable[[duckdb.DuckDBPyConnection], None]]] = list(_migrations.MIGRATIONS)

# Former in-module names of the migration functions (kept importable).
_migration_2_content_digests = _migrations.m0002_content_digests.apply
_migration_3_produced_by = _migrations.m0003_produced_by.apply
_migration_4_market_wide_and_pit = _migrations.m0004_market_wide_and_pit.apply
_migration_6_extractor_runs = _migrations.m0006_extractor_runs.apply
_migration_7_agent_runs = _migrations.m0007_agent_runs.apply
_migration_8_market_wide_event_risk = _migrations.m0008_market_wide_event_risk.apply
_migration_9_agent_evidence = _migrations.m0009_agent_evidence.apply
_migration_10_agent_findings = _migrations.m0010_agent_findings.apply
_migration_11_snapshot_session_date = _migrations.m0011_snapshot_session_date.apply
_migration_12_agent_findings_rebuild = _migrations.m0012_agent_findings_rebuild.apply
_migration_13_agent_finding_issues = _migrations.m0013_agent_finding_issues.apply
_migration_experiment_loop = _migrations.m0014_experiment_loop.apply
_migration_ambiguity_mode_verdicts = _migrations.m0015_ambiguity_mode_verdicts.apply
_migration_forward_confirmation = _migrations.m0016_forward_confirmation.apply
_migration_17_snapshot_produced_by = _migrations.m0017_snapshot_produced_by.apply
_migration_18_ops_alerts = _migrations.m0018_ops_alerts.apply

BASE_SCHEMA_VERSION = 1
LATEST_SCHEMA_VERSION = max([BASE_SCHEMA_VERSION] + [m[0] for m in MIGRATIONS])


def _exec_script(conn: duckdb.DuckDBPyConnection, script: str) -> None:
    for stmt in script.strip().split(";\n"):
        stmt = stmt.strip()
        if stmt:
            conn.execute(stmt)


def read_schema_version(conn: duckdb.DuckDBPyConnection) -> int | None:
    try:
        row = conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
    except duckdb.CatalogException:
        return None
    return int(row[0]) if row else None


def apply_schema(conn: duckdb.DuckDBPyConnection) -> int:
    """Create the base schema if needed, then apply pending migrations in order.

    Returns the resulting schema version. Raises if the file was written by a
    newer schema than this code understands, or if a migration fails (the
    failing migration is rolled back and the version is not bumped).
    """
    _exec_script(conn, _SCHEMA)
    conn.execute("INSERT OR IGNORE INTO metadata VALUES ('schema_version', ?)", [str(BASE_SCHEMA_VERSION)])
    current = read_schema_version(conn) or BASE_SCHEMA_VERSION
    if current > LATEST_SCHEMA_VERSION:
        raise RuntimeError(
            f"Database schema_version={current} is newer than this build supports "
            f"({LATEST_SCHEMA_VERSION}); refusing to start"
        )
    for version, description, fn in MIGRATIONS:
        if version <= current:
            continue
        logger.info("duckdb migrating schema %d -> %d: %s", current, version, description)
        conn.execute("BEGIN")
        try:
            fn(conn)
            conn.execute("UPDATE metadata SET value=? WHERE key='schema_version'", [str(version)])
            conn.execute(
                "INSERT OR REPLACE INTO metadata VALUES (?, ?)",
                [f"migration_{version}_applied_at", datetime.now(UTC).isoformat()],
            )
            conn.execute("COMMIT")
        except Exception:
            with contextlib.suppress(Exception):
                conn.execute("ROLLBACK")
            logger.error("duckdb migration to schema %d failed", version, exc_info=True)
            raise
        current = version
    return current


class DuckDatabase:
    """Thread-safe DuckDB database with async interface and reconnect resilience."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._conn: duckdb.DuckDBPyConnection | None = None
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="duckdb")
        self.schema_version: int | None = None

    # ── Schema ────────────────────────────────────────────────────────────────

    def _init_schema(self) -> None:
        assert self._conn is not None
        self.schema_version = apply_schema(self._conn)

    def _init_ops_schema(self) -> None:
        # Security/ops tables (kill switch, audit trails) live in storage/ops_store.py,
        # independent of the intelligence schema above.
        from alt_agi.storage.ops_store import init_ops_schema  # noqa: PLC0415

        assert self._conn is not None
        init_ops_schema(self._conn)

    def _seed_builtin_profiles(self) -> None:
        # Identity only. The opening-range pipeline does not read this row.
        from alt_agi.storage.repos.profiles import seed_builtin_profiles  # noqa: PLC0415

        assert self._conn is not None
        try:
            seed_builtin_profiles(self._conn)
        except duckdb.Error:
            # A display copy only (builtins are read from code): it must never stop startup.
            logger.error("duckdb: builtin persona profiles were not seeded", exc_info=True)

    # ── Connection lifecycle ──────────────────────────────────────────────────

    def connect(self) -> None:
        """Open DuckDB connection and initialise schema. Call from thread pool."""
        self._conn = duckdb.connect(self._path)
        self._init_schema()
        self._init_ops_schema()
        self._seed_builtin_profiles()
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
        self._seed_builtin_profiles()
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
            return await self.run_async(lambda: self._db.execute("SELECT 1").fetchone() is not None)
        except Exception:
            return False

    async def current_schema_version(self) -> int | None:
        """Schema version as recorded in the database file (metadata.schema_version)."""
        return await self.run_async(lambda: read_schema_version(self._db))

    async def get_metadata(self, key: str) -> str | None:
        def _do():
            row = self._db.execute("SELECT value FROM metadata WHERE key=?", [key]).fetchone()
            return row[0] if row else None

        return await self.run_async(_do)

    # ── Maintenance ───────────────────────────────────────────────────────────

    async def checkpoint(self) -> None:
        """Force DuckDB to flush and write a clean checkpoint file."""

        def _do():
            self._db.execute("CHECKPOINT")

        await self.run_async(_do)
        logger.info("duckdb checkpoint completed path=%s", self._path)

    async def table_stats(self) -> dict[str, Any]:
        """Return row counts per table and database file size."""
        tables = [*MONITORED_TABLES, "metadata"]

        def _do() -> dict[str, int]:
            counts: dict[str, int] = {}
            for t in tables:
                try:
                    # S608: table name from an internal constant list.
                    row = self._db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()  # noqa: S608
                    counts[t] = row[0] if row else 0
                except Exception:
                    counts[t] = -1
            return counts

        counts = await self.run_async(_do)

        file_size_bytes: int | None = None
        if self._path not in (":memory:", ""):
            with contextlib.suppress(OSError):
                file_size_bytes = os.path.getsize(self._path)

        return {
            "tables": counts,
            "total_rows": sum(v for v in counts.values() if v >= 0),
            "file_size_bytes": file_size_bytes,
            "file_size_mb": round(file_size_bytes / 1_048_576, 2) if file_size_bytes is not None else None,
            "path": self._path,
        }


# Tables covered by /v1/db/stats, the row-threshold alert and the altagi_db_table_rows
# gauge (metadata is reported by table_stats but never alerted on).
MONITORED_TABLES = (
    "snapshots",
    "intelligence",
    "experiments",
    "experiment_results",
    "quarantine_log",
    "extractor_runs",
    "agent_runs",
    "agent_evidence",
    "agent_findings",
    "agent_finding_issues",
    "ops_alerts",
    "ops_alert_events",
)


class _DuckHolder:
    """The process's current database (set by main.lifespan / tests via ``set_duck``)."""

    current: DuckDatabase | None = None


def get_duck() -> DuckDatabase:
    db = _DuckHolder.current
    if db is None:
        raise RuntimeError("DuckDatabase not initialized — lifespan not started")
    return db


def set_duck(db: DuckDatabase) -> None:
    _DuckHolder.current = db


# ── In-memory generation registry ────────────────────────────────────────────
# Tracks intelligence records currently being produced by the pipeline or Hermes.
# Not persisted — restarts clear it (in-flight work is lost on restart; this is intentional).
# Key: (strategy_id, session_date, typed_output_type)
# Value: metadata dict with TTL anchor for stale detection.


class GenerationRegistry:
    """In-flight generation entries of this process (on ``alt_agi.runtime.AppRuntime``)."""

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str, str], dict] = {}


def _generations() -> dict[tuple[str, str, str], dict]:
    return get_runtime().slot(GenerationRegistry).entries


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
    _generations()[key] = {
        "strategy_id": strategy_id,
        "session_date": session_date,
        "typed_output_type": typed_output_type,
        "producer": producer,
        "snapshot_id": snapshot_id,
        "started_at": datetime.now(UTC).isoformat(),
        "started_monotonic": _time.monotonic(),
    }


def complete_generation(
    strategy_id: str,
    session_date: str,
    typed_output_type: str,
) -> None:
    """Remove a generation entry after the record is successfully published or on error."""
    key = (strategy_id, session_date, typed_output_type)
    _generations().pop(key, None)


def get_generation_registry() -> list[dict]:
    """Return active (non-stale) generation entries, purging expired ones."""
    now = _time.monotonic()
    registry = _generations()
    stale = [k for k, v in registry.items() if now - v["started_monotonic"] > _GENERATION_TTL_SECONDS]
    for k in stale:
        registry.pop(k, None)
    return list(registry.values())
