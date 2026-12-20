"""Schema migration 20: persona profiles.

Frozen: never edit — schema changes are new migrations. Imports only the standard
library, duckdb and ``alt_agi.storage.migrations._*`` helpers
(tests/unit/test_migrations_frozen.py).

One row per custom profile: the validated profile document (``contracts.profile.
PersonaProfile`` as JSON) keyed by strategy_id. Builtin profiles (ALT-ORB-01) are code and
are never stored here, so the opening-range gate does not depend on this table.
"""

from __future__ import annotations

import duckdb

VERSION = 20
DESCRIPTION = "persona profiles — one validated profile document per strategy_id"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS persona_profiles (
            strategy_id  VARCHAR PRIMARY KEY,
            template     VARCHAR NOT NULL,
            document     JSON NOT NULL,
            recorded_at  TIMESTAMPTZ NOT NULL,
            updated_at   TIMESTAMPTZ NOT NULL
        )
    """)
