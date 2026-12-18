"""Schema migration 9: agent_evidence — per-run evidence ledger (server-minted evidence ids).

Formerly ``storage/evidence_ledger.migration_9_agent_evidence``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

VERSION = 9
DESCRIPTION = "agent_evidence — per-run evidence ledger (server-minted evidence ids)"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_evidence (
            evidence_id      VARCHAR PRIMARY KEY,
            run_id           VARCHAR NOT NULL,
            seq              INTEGER NOT NULL,
            tool             VARCHAR NOT NULL,
            args             JSON,
            payload          JSON,
            payload_sha256   VARCHAR NOT NULL,
            payload_bytes    INTEGER NOT NULL,
            payload_kept     BOOLEAN NOT NULL,
            source           VARCHAR NOT NULL,
            source_reference VARCHAR NOT NULL,
            as_of            TIMESTAMPTZ,
            known_at         TIMESTAMPTZ NOT NULL,
            derived_from     JSON,
            inputs           JSON,
            recorded_at      TIMESTAMPTZ NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_evidence_run ON agent_evidence (run_id, seq)")
