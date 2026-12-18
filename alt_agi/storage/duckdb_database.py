"""DuckDB intelligence persistence layer.

Design:
- Single-writer ThreadPoolExecutor (max_workers=1) + RLock: no concurrent write corruption.
- All async methods submit to executor; callers await the future.
- Native TIMESTAMPTZ columns; no string-based timestamp comparisons.
- Explicit BEGIN/COMMIT/ROLLBACK for all multi-statement operations.
- Reconnect on transient connection errors (one retry, then re-raise).
- Schema version tracked in metadata.schema_version; ordered, idempotent
  migrations (``MIGRATIONS``) upgrade an existing file in place at connect.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, UTC
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar
from collections.abc import Callable

import duckdb

logger = logging.getLogger(__name__)
T = TypeVar("T")

# Version-1 base schema. Never edit: it is the starting point every database is
# brought up from (fresh files run it, then all migrations). Schema changes go in
# MIGRATIONS below so existing production files are upgraded in place.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS metadata (
    key    VARCHAR PRIMARY KEY,
    value  VARCHAR NOT NULL
);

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
        row = dict(zip(cols, r))
        conn.execute(
            "UPDATE intelligence SET content_digest=? WHERE intelligence_id=?",
            [intelligence_digest(row), row["intelligence_id"]],
        )

    cur = conn.execute("SELECT * FROM snapshots WHERE canonical_digest IS NULL")
    cols = [d[0] for d in cur.description]
    for r in cur.fetchall():
        row = dict(zip(cols, r))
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


def _migration_2_content_digests(conn: duckdb.DuckDBPyConnection) -> None:
    """Add server-computed content digest columns and backfill existing rows."""
    conn.execute("ALTER TABLE intelligence ADD COLUMN IF NOT EXISTS content_digest VARCHAR")
    conn.execute("ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS canonical_digest VARCHAR")
    conn.execute("ALTER TABLE experiments ADD COLUMN IF NOT EXISTS content_digest VARCHAR")
    conn.execute("ALTER TABLE experiment_results ADD COLUMN IF NOT EXISTS content_digest VARCHAR")
    backfill_digests(conn)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_intel_supersedes ON intelligence (supersedes_id)")


def _migration_3_produced_by(conn: duckdb.DuckDBPyConnection) -> None:
    """Server-assigned provenance: the authenticated principal that wrote each record."""
    conn.execute("ALTER TABLE intelligence ADD COLUMN IF NOT EXISTS produced_by VARCHAR")


def _migration_4_market_wide_and_pit(conn: duckdb.DuckDBPyConnection) -> None:
    """Strategy-neutral market-wide public records + point-in-time read indexes.

    1. PUBLIC_OBSERVATION MarketRegimeAssessment / PremktScanResult rows written with a
       concrete strategy_id (e.g. ALT-ORB-01) are re-stamped with the reserved
       MARKET_WIDE_STRATEGY_ID, and their content_digest is recomputed, so the
       deploy-day pipeline run (which now writes __market__) finds, supersedes and
       idempotently replays them instead of 409-ing. Quarantined rows are left as-is
       (audit-only). Idempotent: only rows not already stamped are touched.
    2. Indexes for known_at reads: quarantine_log (record_type, record_id) for the
       as-of-known_at source_type join, and intelligence (strategy_id,
       typed_output_type, recorded_at) for strategy-scoped point-in-time listings.
    """
    _restamp_market_wide(conn, ("MarketRegimeAssessment", "PremktScanResult"))
    conn.execute("CREATE INDEX IF NOT EXISTS idx_quarantine_type_id ON quarantine_log (record_type, record_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_intel_strategy_type_recorded "
        "ON intelligence (strategy_id, typed_output_type, recorded_at)"
    )


def _restamp_market_wide(conn: duckdb.DuckDBPyConnection, typed_output_types) -> None:
    """Re-stamp PUBLIC_OBSERVATION rows of ``typed_output_types`` with __market__ and
    recompute their content_digest. Idempotent (only unstamped rows are touched)."""
    from alt_agi.contracts.core import MARKET_WIDE_STRATEGY_ID  # noqa: PLC0415
    from alt_agi.storage.digests import intelligence_digest  # noqa: PLC0415

    types = sorted(typed_output_types)
    placeholders = ",".join("?" * len(types))
    # S608: only ? placeholders are interpolated.
    cur = conn.execute(
        f"SELECT * FROM intelligence WHERE source_type='PUBLIC_OBSERVATION' "  # noqa: S608
        f"AND typed_output_type IN ({placeholders}) AND strategy_id <> ?",
        [*types, MARKET_WIDE_STRATEGY_ID],
    )
    cols = [d[0] for d in cur.description]
    for r in cur.fetchall():
        row = dict(zip(cols, r))
        row["strategy_id"] = MARKET_WIDE_STRATEGY_ID
        conn.execute(
            "UPDATE intelligence SET strategy_id=?, content_digest=? WHERE intelligence_id=?",
            [MARKET_WIDE_STRATEGY_ID, intelligence_digest(row), row["intelligence_id"]],
        )


def _migration_8_market_wide_event_risk(conn: duckdb.DuckDBPyConnection) -> None:
    """EventCalendar / EligibilityAssessment became market-wide typed outputs: re-stamp
    any PUBLIC_OBSERVATION row written with a concrete strategy_id as __market__ (the
    pipeline already wrote them as __market__, so this normally touches nothing)."""
    _restamp_market_wide(conn, ("EventCalendar", "EligibilityAssessment"))


def _migration_6_extractor_runs(conn: duckdb.DuckDBPyConnection) -> None:
    """LLM extractor provenance table — DDL owned by alt_agi/storage/repos/extractor_runs.py."""
    from alt_agi.storage.repos.extractor_runs import migration_6_extractor_runs  # noqa: PLC0415

    migration_6_extractor_runs(conn)


def _migration_7_agent_runs(conn: duckdb.DuckDBPyConnection) -> None:
    """agent_runs — one row per agent-tier run (post-close debrief / on-demand skill).

    ``run_id`` is minted by alt-agi before the run is submitted and is the
    producer_run_id stamped on every record the run writes; ``harness_run_id`` is the
    gateway's own id (Hermes ``run_…``) used for status/stop calls.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_runs (
            run_id              VARCHAR PRIMARY KEY,
            harness_run_id      VARCHAR,
            skill               VARCHAR NOT NULL,
            trigger             VARCHAR NOT NULL,
            args                JSON,
            session_date        VARCHAR,
            status              VARCHAR NOT NULL,
            started_at          TIMESTAMPTZ NOT NULL,
            finished_at         TIMESTAMPTZ,
            usage               JSON,
            runtime             JSON,
            tools_called        JSON,
            skill_loaded        BOOLEAN NOT NULL DEFAULT FALSE,
            verified            BOOLEAN NOT NULL DEFAULT FALSE,
            error               VARCHAR,
            produced_record_ids JSON,
            requested_by        VARCHAR
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_runs_skill ON agent_runs (skill, session_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_runs_started ON agent_runs (started_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_intel_producer_run ON intelligence (producer_run_id)")


def _migration_9_agent_evidence(conn: duckdb.DuckDBPyConnection) -> None:
    """agent_evidence — per-run evidence ledger (DDL owned by storage/evidence_ledger.py)."""
    from alt_agi.storage.evidence_ledger import migration_9_agent_evidence  # noqa: PLC0415

    migration_9_agent_evidence(conn)


def _migration_10_agent_findings(conn: duckdb.DuckDBPyConnection) -> None:
    """agent_findings — reviewable agent findings (DDL owned by storage/agent_findings.py)."""
    from alt_agi.storage.agent_findings import migration_10_agent_findings  # noqa: PLC0415

    migration_10_agent_findings(conn)


# Post-session snapshot types whose payload ``session_date`` names the session they
# describe. Only these get an inferred session_date (POST /v1/snapshots, backend import,
# migration 11); every other type (CANDIDATES, MARKET, UNIVERSE, …) keeps exactly the
# context the producer sent.
SESSION_DATE_INFERRED_TYPES = frozenset({"TRADE_OUTCOME", "EXECUTIONS", "PERFORMANCE"})


def _migration_11_snapshot_session_date(conn: duckdb.DuckDBPyConnection) -> None:
    """Backfill snapshots.session_date from the payload's ISO session_date where NULL.

    alt-backend's orb_eod published TRADE_OUTCOME without context.session_date, so the
    debrief's session-scoped reads never found them. POST /v1/snapshots now infers the
    date from ``payload.session_date`` for the post-session types only
    (``SESSION_DATE_INFERRED_TYPES``: TRADE_OUTCOME, EXECUTIONS, PERFORMANCE); this
    applies the same rule to stored rows. The canonical digest is NOT recomputed: an
    inferred date is excluded from the digest at insert time too, so replays stay
    idempotent. Idempotent (NULLs only).
    """
    types = sorted(SESSION_DATE_INFERRED_TYPES)
    # S608: composed from fixed internal SQL fragments; every value is bound.
    conn.execute(
        r"""
        UPDATE snapshots
           SET session_date = json_extract_string(payload, '$.session_date')
         WHERE session_date IS NULL
           AND snapshot_type IN ("""  # noqa: S608
        + ", ".join("?" for _ in types)
        + r""")
           AND regexp_full_match(coalesce(json_extract_string(payload, '$.session_date'), ''),
                                 '\d{4}-\d{2}-\d{2}')
           AND try_cast(json_extract_string(payload, '$.session_date') AS DATE) IS NOT NULL
    """,
        types,
    )
    # Agent-run outcome (published | no_op) — a run may legitimately end with "nothing to
    # review" when the relevant reads returned zero rows (agent_tier/service.py).
    conn.execute("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS outcome VARCHAR")
    conn.execute("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS outcome_detail JSON")


def _migration_12_agent_findings_rebuild(conn: duckdb.DuckDBPyConnection) -> None:
    """agent_findings: environment column + (kind, strategy_id, skill, statement_hash)
    key for files created by an earlier build of migration 10 (never deployed to
    production; production is schema 8). Rebuilt, not altered in place — see
    storage/agent_findings.migration_12_rebuild_agent_findings."""
    from alt_agi.storage.agent_findings import migration_12_rebuild_agent_findings  # noqa: PLC0415

    migration_12_rebuild_agent_findings(conn)


def _migration_13_agent_finding_issues(conn: duckdb.DuckDBPyConnection) -> None:
    """agent_finding_issues — GitHub issue per escalated finding (DDL in storage/agent_findings.py)."""
    from alt_agi.storage.agent_findings import migration_13_agent_finding_issues  # noqa: PLC0415

    migration_13_agent_finding_issues(conn)


def _migration_experiment_loop(conn: duckdb.DuckDBPyConnection) -> None:
    """experiment_catalogs + experiment_lifecycle (DDL owned by storage/experiment_loop.py).
    Self-contained and idempotent: renumbering it on a rebase only changes its MIGRATIONS entry."""
    from alt_agi.storage.experiment_loop import migration_experiment_loop  # noqa: PLC0415

    migration_experiment_loop(conn)


def _migration_ambiguity_mode_verdicts(conn: duckdb.DuckDBPyConnection) -> None:
    """experiment_lifecycle.mode_verdicts / replication_mode_verdicts (v1.5 ambiguity robustness)."""
    from alt_agi.storage.experiment_loop import migration_ambiguity_mode_verdicts  # noqa: PLC0415

    migration_ambiguity_mode_verdicts(conn)


def _migration_forward_confirmation(conn: duckdb.DuckDBPyConnection) -> None:
    """experiment_lifecycle corner sensitivity (v1.6) + forward confirmation columns (v1.7);
    PROMOTED → MONITORING (DDL owned by storage/experiment_loop.py)."""
    from alt_agi.storage.experiment_loop import migration_forward_confirmation  # noqa: PLC0415

    migration_forward_confirmation(conn)


SNAPSHOT_PRODUCED_BY_SINCE_KEY = "snapshots_produced_by_since"


def _migration_17_snapshot_produced_by(conn: duckdb.DuckDBPyConnection) -> None:
    """snapshots.produced_by — the authenticated principal (or in-process importer) that
    wrote each snapshot. Existing rows stay NULL (legacy); the instant the column appeared
    is kept in metadata so a NULL row recorded later is never treated as legacy."""
    conn.execute("ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS produced_by VARCHAR")
    conn.execute(
        "INSERT OR IGNORE INTO metadata VALUES (?, ?)",
        [SNAPSHOT_PRODUCED_BY_SINCE_KEY, datetime.now(UTC).isoformat()],
    )


def _migration_18_ops_alerts(conn: duckdb.DuckDBPyConnection) -> None:
    """ops_alerts / ops_alert_events / ops_monitoring_heartbeat (DDL in storage/ops_alerts.py)."""
    from alt_agi.storage.ops_alerts import migration_18_ops_alerts  # noqa: PLC0415

    migration_18_ops_alerts(conn)


# Ordered (version, description, fn). Each fn must be idempotent (IF NOT EXISTS,
# backfill only NULLs) so a crash between DDL and the version bump is safe.
MIGRATIONS: list[tuple[int, str, Callable[[duckdb.DuckDBPyConnection], None]]] = [
    (2, "content digest columns for idempotency/conflict detection", _migration_2_content_digests),
    (3, "intelligence.produced_by — server-assigned record provenance", _migration_3_produced_by),
    (
        4,
        "market-wide public records strategy-neutral (__market__) + point-in-time indexes",
        _migration_4_market_wide_and_pit,
    ),
    # 5 intentionally unused (the eligibility/alerting work needed no schema change).
    (6, "extractor_runs — LLM extractor provenance", _migration_6_extractor_runs),
    (7, "agent_runs — agent-tier run ledger (provenance, verification)", _migration_7_agent_runs),
    (8, "EventCalendar / EligibilityAssessment market-wide (__market__)", _migration_8_market_wide_event_risk),
    (9, "agent_evidence — per-run evidence ledger (server-minted evidence ids)", _migration_9_agent_evidence),
    (10, "agent_findings — reviewable agent findings (value measurement)", _migration_10_agent_findings),
    (
        11,
        "snapshots.session_date from payload (TRADE_OUTCOME/EXECUTIONS/PERFORMANCE); agent_runs.outcome",
        _migration_11_snapshot_session_date,
    ),
    (
        12,
        "agent_findings rebuilt: environment (from the producing run) + (kind, strategy, skill, hash) key",
        _migration_12_agent_findings_rebuild,
    ),
    (
        13,
        "agent_finding_issues — GitHub issue filed for an auto-escalated finding + synced state",
        _migration_13_agent_finding_issues,
    ),
    (14, "experiment loop — parameter catalogs + experiment lifecycle", _migration_experiment_loop),
    (15, "experiment_lifecycle per-ambiguity-mode verdicts (v1.5)", _migration_ambiguity_mode_verdicts),
    (
        16,
        "experiment_lifecycle corner sensitivity (v1.6) + forward confirmation / reversal (v1.7)",
        _migration_forward_confirmation,
    ),
    (17, "snapshots.produced_by — server-assigned snapshot provenance", _migration_17_snapshot_produced_by),
    (
        18,
        "ops alerts — Alertmanager/worker alert state, notification log, monitoring heartbeat",
        _migration_18_ops_alerts,
    ),
]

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
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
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
    _GENERATION_REGISTRY.pop(key, None)


def get_generation_registry() -> list[dict]:
    """Return active (non-stale) generation entries, purging expired ones."""
    now = _time.monotonic()
    stale = [k for k, v in _GENERATION_REGISTRY.items() if now - v["started_monotonic"] > _GENERATION_TTL_SECONDS]
    for k in stale:
        _GENERATION_REGISTRY.pop(k, None)
    return list(_GENERATION_REGISTRY.values())
