"""Schema migration 21: a profile's loss limit and hard-stop names.

Frozen: never edit — schema changes are new migrations. Imports only the standard
library, duckdb and ``alt_agi.storage.migrations._*`` helpers.
"""

from __future__ import annotations

import duckdb

VERSION = 21
DESCRIPTION = "persona profile loss limit and hard-stop symbols"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("ALTER TABLE persona_profiles ADD COLUMN IF NOT EXISTS loss_limit DECIMAL(18,2)")
    conn.execute("ALTER TABLE persona_profiles ADD COLUMN IF NOT EXISTS hard_stop_symbols JSON")
