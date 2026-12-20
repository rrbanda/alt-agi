"""Schema migration 22: a profile rule that the book is flat into an event.

Frozen: never edit — schema changes are new migrations. Imports only the standard
library, duckdb and ``alt_agi.storage.migrations._*`` helpers.
"""

from __future__ import annotations

import duckdb

VERSION = 22
DESCRIPTION = "persona profile always-flat-into-event rule"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("ALTER TABLE persona_profiles ADD COLUMN IF NOT EXISTS always_flat BOOLEAN")
    conn.execute("UPDATE persona_profiles SET always_flat=false WHERE always_flat IS NULL")
