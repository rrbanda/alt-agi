"""Schema migration 26: stored value verdicts (spec 0021).

Frozen: never edit — schema changes are new migrations. Imports only the standard
library, duckdb and ``alt_agi.storage.migrations._*`` helpers
(tests/unit/test_migrations_frozen.py).

``value_evidence``: one row per (report kind, evidence key): the lever / gate report computed for that exact
evidence state. Reads return it instead of recomputing; a new session's records change the key.
"""

from __future__ import annotations

import duckdb

VERSION = 26
DESCRIPTION = "stored value verdicts (lever / gate reports per evidence state)"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS value_evidence (
            evidence_key  VARCHAR PRIMARY KEY,
            kind          VARCHAR NOT NULL,
            params_key    VARCHAR NOT NULL,         -- the query (kind + scope + options); only its latest row is kept
            report        JSON NOT NULL,
            computed_at   TIMESTAMPTZ NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_value_evidence_params ON value_evidence (params_key)")
