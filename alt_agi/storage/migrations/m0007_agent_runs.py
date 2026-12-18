"""Schema migration 7: agent_runs — agent-tier run ledger (provenance, verification).

Formerly ``storage/duckdb_database._migration_7_agent_runs``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

VERSION = 7
DESCRIPTION = "agent_runs — agent-tier run ledger (provenance, verification)"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    """agent_runs — one row per agent-tier run (post-close debrief / on-demand skill).

    ``run_id`` is minted by alt-agi before the run is submitted and is the
    producer_run_id stamped on every record the run writes; ``harness_run_id`` is the
    gateway's own id (Hermes ``run_…``) used for status/stop calls.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_runs (
            run_id              VARCHAR PRIMARY KEY,
            harness_run_id      VARCHAR,
            skill               VARCHAR NOT NULL,
            trigger             VARCHAR NOT NULL,
            args                JSON,
            session_date        VARCHAR,
            status              VARCHAR NOT NULL,
            started_at          TIMESTAMPTZ NOT NULL,
            finished_at         TIMESTAMPTZ,
            usage               JSON,
            runtime             JSON,
            tools_called        JSON,
            skill_loaded        BOOLEAN NOT NULL DEFAULT FALSE,
            verified            BOOLEAN NOT NULL DEFAULT FALSE,
            error               VARCHAR,
            produced_record_ids JSON,
            requested_by        VARCHAR
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_runs_skill ON agent_runs (skill, session_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_runs_started ON agent_runs (started_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_intel_producer_run ON intelligence (producer_run_id)")
