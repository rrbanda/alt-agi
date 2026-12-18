"""Schema migration 15: experiment_lifecycle per-ambiguity-mode verdicts (v1.5).

Formerly ``storage/experiment_loop.migration_ambiguity_mode_verdicts``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

VERSION = 15
DESCRIPTION = "experiment_lifecycle per-ambiguity-mode verdicts (v1.5)"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    """v1.5: per-ambiguity-mode verdicts ({"conservative", "optimistic"}) of the primary and
    replication results. NULL = the runner posted no modes (provisional). Idempotent."""
    conn.execute("ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS mode_verdicts JSON")
    conn.execute("ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS replication_mode_verdicts JSON")
