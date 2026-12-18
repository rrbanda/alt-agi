"""Schema migration 6: extractor_runs — LLM extractor provenance.

Formerly ``alt_agi/extractors/store.migration_6_extractor_runs``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

VERSION = 6
DESCRIPTION = "extractor_runs — LLM extractor provenance"


EXTRACTOR_RUNS_DDL = [
    """
    CREATE TABLE IF NOT EXISTS extractor_runs (
        run_id           VARCHAR PRIMARY KEY,
        task             VARCHAR NOT NULL,
        task_version     VARCHAR NOT NULL,
        prompt_sha256    VARCHAR NOT NULL,
        model            VARCHAR NOT NULL,
        provider         VARCHAR NOT NULL,
        params           JSON NOT NULL,
        input_digest     VARCHAR NOT NULL,
        input            JSON NOT NULL,
        raw_response     VARCHAR,
        parsed           JSON,
        valid            BOOLEAN NOT NULL,
        error            VARCHAR,
        latency_ms       INTEGER,
        created_at       TIMESTAMPTZ NOT NULL,
        intelligence_id  VARCHAR,
        content_digest   VARCHAR NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_xruns_created ON extractor_runs (created_at)",
    "CREATE INDEX IF NOT EXISTS idx_xruns_task_prompt ON extractor_runs (task, prompt_sha256)",
    "CREATE INDEX IF NOT EXISTS idx_xruns_intel ON extractor_runs (intelligence_id)",
]


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    for stmt in EXTRACTOR_RUNS_DDL:
        conn.execute(stmt)
