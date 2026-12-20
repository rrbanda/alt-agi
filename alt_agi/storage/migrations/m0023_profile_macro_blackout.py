"""Schema migration 23: minutes a profile stands aside around a macro print.

Frozen: never edit — schema changes are new migrations. Imports only the standard
library, duckdb and ``alt_agi.storage.migrations._*`` helpers.
"""

from __future__ import annotations

import duckdb

VERSION = 23
DESCRIPTION = "persona profile macro-print blackout minutes"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("ALTER TABLE persona_profiles ADD COLUMN IF NOT EXISTS macro_blackout_minutes INTEGER")
