"""Schema migration 22: persons.

Frozen: never edit — schema changes are new migrations. Imports only the standard
library, duckdb and ``alt_agi.storage.migrations._*`` helpers
(tests/unit/test_migrations_frozen.py).

One row per person (``contracts.person.Person`` as JSON): the principals that act for them and the
strategies run for them. Advisory pots are profiles whose document names the person as owner.
"""

from __future__ import annotations

import duckdb

VERSION = 22
DESCRIPTION = "persons — who owns which pots and which principals act for them"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS persons (
            person_id    VARCHAR PRIMARY KEY,
            document     JSON NOT NULL,
            recorded_at  TIMESTAMPTZ NOT NULL,
            updated_at   TIMESTAMPTZ NOT NULL
        )
    """)
