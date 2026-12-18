"""Schema migration 17: snapshots.produced_by — server-assigned snapshot provenance.

Formerly ``storage/duckdb_database._migration_17_snapshot_produced_by``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

from datetime import datetime, UTC

import duckdb

VERSION = 17
DESCRIPTION = "snapshots.produced_by — server-assigned snapshot provenance"


SNAPSHOT_PRODUCED_BY_SINCE_KEY = "snapshots_produced_by_since"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    """snapshots.produced_by — the authenticated principal (or in-process importer) that
    wrote each snapshot. Existing rows stay NULL (legacy); the instant the column appeared
    is kept in metadata so a NULL row recorded later is never treated as legacy."""
    conn.execute("ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS produced_by VARCHAR")
    conn.execute(
        "INSERT OR IGNORE INTO metadata VALUES (?, ?)",
        [SNAPSHOT_PRODUCED_BY_SINCE_KEY, datetime.now(UTC).isoformat()],
    )
