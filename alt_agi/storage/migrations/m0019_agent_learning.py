"""Schema migration 19: agent learning — tool-failure ledger + governed lessons.

Frozen: never edit — schema changes are new migrations. Imports only the standard
library, duckdb and ``alt_agi.storage.migrations._*`` helpers
(tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

VERSION = 19
DESCRIPTION = "agent learning — tool-failure ledger + governed lessons"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_tool_failures (
            failure_id    VARCHAR PRIMARY KEY,      -- tf_<run hex>_<seq>
            run_id        VARCHAR NOT NULL,
            skill         VARCHAR NOT NULL,
            environment   VARCHAR,                  -- the run's account environment
            seq           INTEGER NOT NULL,
            tool          VARCHAR NOT NULL,
            error_class   VARCHAR NOT NULL,         -- normalised signature (no values)
            message       VARCHAR NOT NULL,         -- the error as the agent saw it, truncated
            args_sha256   VARCHAR,
            recorded_at   TIMESTAMPTZ NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_tool_failures_run ON agent_tool_failures (run_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_tool_failures_sig ON agent_tool_failures (tool, error_class, recorded_at)"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_lessons (
            lesson_id          VARCHAR PRIMARY KEY,  -- les_<hash>
            text               VARCHAR NOT NULL,
            text_hash          VARCHAR NOT NULL,
            tool               VARCHAR NOT NULL,
            error_class        VARCHAR NOT NULL,
            data_scope         VARCHAR NOT NULL,     -- public | account
            environment        VARCHAR,              -- the proposing run's account environment
            status             VARCHAR NOT NULL,     -- active | retired
            proposed_by_run    VARCHAR NOT NULL,
            proposed_by_skill  VARCHAR NOT NULL,
            cited_failures     JSON NOT NULL DEFAULT '[]',  -- [{failure_id, message}] copied at proposal
            created_at         TIMESTAMPTZ NOT NULL,
            deliveries         INTEGER NOT NULL DEFAULT 0,
            last_delivered_at  TIMESTAMPTZ,
            evaluation         JSON NOT NULL DEFAULT '{}',
            retired_at         TIMESTAMPTZ,
            retired_by         VARCHAR,
            retire_reason      VARCHAR
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_lessons_status ON agent_lessons (status, created_at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_lesson_deliveries (
            lesson_id     VARCHAR NOT NULL,
            run_id        VARCHAR NOT NULL,
            skill         VARCHAR NOT NULL,
            delivered_at  TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (lesson_id, run_id)
        )
    """)
