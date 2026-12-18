# ruff: noqa: B905 — frozen verbatim copy; a lint fix would edit released migration code.
"""Schema migration 2: content digest columns for idempotency/conflict detection.

Formerly ``storage/duckdb_database._migration_2_content_digests + backfill_digests``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

from alt_agi.storage.migrations._digests_v1 import (
    experiment_digest,
    experiment_result_digest,
    intelligence_digest,
    resolve_snapshot_digests,
)

VERSION = 2
DESCRIPTION = "content digest columns for idempotency/conflict detection"


def backfill_digests(conn: duckdb.DuckDBPyConnection) -> None:
    """Compute content digests for rows that do not have one yet (idempotent).

    Used by migration 2 and by out-of-band loaders (migrate_sqlite) that insert
    rows without going through the repositories.
    """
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


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    """Add server-computed content digest columns and backfill existing rows."""
    conn.execute("ALTER TABLE intelligence ADD COLUMN IF NOT EXISTS content_digest VARCHAR")
    conn.execute("ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS canonical_digest VARCHAR")
    conn.execute("ALTER TABLE experiments ADD COLUMN IF NOT EXISTS content_digest VARCHAR")
    conn.execute("ALTER TABLE experiment_results ADD COLUMN IF NOT EXISTS content_digest VARCHAR")
    backfill_digests(conn)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_intel_supersedes ON intelligence (supersedes_id)")
