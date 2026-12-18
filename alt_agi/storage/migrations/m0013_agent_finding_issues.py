"""Schema migration 13: agent_finding_issues — GitHub issue filed for an auto-escalated finding + synced state.

Formerly ``storage/agent_findings.migration_13_agent_finding_issues``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

VERSION = 13
DESCRIPTION = "agent_finding_issues — GitHub issue filed for an auto-escalated finding + synced state"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    """agent_finding_issues — the GitHub issue filed for an escalated finding (one per
    finding) and its last synced state. A separate table, not new agent_findings
    columns: DuckDB refuses ALTER TABLE ADD COLUMN on a table with indexes."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_finding_issues (
            finding_id        VARCHAR PRIMARY KEY,
            issue_url         VARCHAR NOT NULL,
            issue_number      INTEGER NOT NULL,
            filed_by          VARCHAR NOT NULL,
            filed_at          TIMESTAMPTZ NOT NULL,
            state             VARCHAR NOT NULL DEFAULT 'open',
            state_reason      VARCHAR,
            state_updated_at  TIMESTAMPTZ,
            state_updated_by  VARCHAR
        )
    """)
