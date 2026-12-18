"""Schema migration 10: agent_findings — reviewable agent findings (value measurement).

Formerly ``storage/agent_findings.migration_10_agent_findings``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

VERSION = 10
DESCRIPTION = "agent_findings — reviewable agent findings (value measurement)"


def _create_table(conn: duckdb.DuckDBPyConnection, name: str) -> None:
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {name} (
            finding_id           VARCHAR PRIMARY KEY,
            run_id               VARCHAR NOT NULL,
            intelligence_id      VARCHAR NOT NULL,
            kind                 VARCHAR NOT NULL,
            statement            VARCHAR NOT NULL,
            statement_hash       VARCHAR NOT NULL,
            grounded_in          JSON,
            status               VARCHAR NOT NULL DEFAULT 'open',
            reviewer             VARCHAR,
            review_note          VARCHAR,
            actioned_ref         VARCHAR,
            created_at           TIMESTAMPTZ NOT NULL,
            reviewed_at          TIMESTAMPTZ,
            occurrences          INTEGER NOT NULL DEFAULT 1,
            last_seen_at         TIMESTAMPTZ NOT NULL,
            last_run_id          VARCHAR,
            last_intelligence_id VARCHAR,
            skill                VARCHAR,
            session_date         VARCHAR,
            strategy_id          VARCHAR,
            details              JSON,
            environment          VARCHAR
        )
    """)


_KEY_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_findings_key "
    "ON agent_findings (kind, strategy_id, skill, statement_hash)"
)


def _create_indexes(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute(_KEY_INDEX)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_findings_status ON agent_findings (status, created_at)")


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    _create_table(conn, "agent_findings")
    _create_indexes(conn)
