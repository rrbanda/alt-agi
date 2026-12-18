"""Schema migration 3: intelligence.produced_by — server-assigned record provenance.

Formerly ``storage/duckdb_database._migration_3_produced_by``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

VERSION = 3
DESCRIPTION = "intelligence.produced_by — server-assigned record provenance"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    """Server-assigned provenance: the authenticated principal that wrote each record."""
    conn.execute("ALTER TABLE intelligence ADD COLUMN IF NOT EXISTS produced_by VARCHAR")
