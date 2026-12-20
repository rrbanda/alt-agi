"""Schema migration 23: person_changes.

Frozen: never edit — schema changes are new migrations. Imports only the standard
library, duckdb and ``alt_agi.storage.migrations._*`` helpers
(tests/unit/test_migrations_frozen.py).

One row per change a person made to one of their pots (``contracts.pot_change.ChangeCard`` as
JSON): the diff with the server-verified old values, where it was written, who asked (principal,
agent run) and whether it was undone. Append-only apart from ``status`` / ``undone_at``.
"""

from __future__ import annotations

import duckdb

VERSION = 23
DESCRIPTION = "person_changes — diff-card ledger of changes persons make to their pots"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS person_changes (
            change_id        VARCHAR PRIMARY KEY,
            person_id        VARCHAR NOT NULL,
            strategy_id      VARCHAR NOT NULL,
            kind             VARCHAR NOT NULL,
            producer_run_id  VARCHAR,
            card             JSON NOT NULL,
            status           VARCHAR NOT NULL,
            recorded_at      TIMESTAMPTZ NOT NULL,
            undone_at        TIMESTAMPTZ
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_person_changes_person ON person_changes (person_id, recorded_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_person_changes_run ON person_changes (producer_run_id)")
