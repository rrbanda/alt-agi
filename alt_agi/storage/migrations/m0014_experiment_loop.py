"""Schema migration 14: experiment loop — parameter catalogs + experiment lifecycle.

Formerly ``storage/experiment_loop.migration_experiment_loop``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import json

import duckdb

VERSION = 14
DESCRIPTION = "experiment loop — parameter catalogs + experiment lifecycle"


LEGACY_REASON = "created before the experiment loop (no variant)"

_DDL = """
CREATE TABLE IF NOT EXISTS experiment_catalogs (
    catalog_digest     VARCHAR PRIMARY KEY,
    catalog_version    VARCHAR NOT NULL,
    params_digest      VARCHAR NOT NULL,
    catalog            JSON NOT NULL,
    published_by       VARCHAR,
    recorded_at        TIMESTAMPTZ NOT NULL,
    last_published_at  TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS experiment_lifecycle (
    experiment_id         VARCHAR PRIMARY KEY,
    status                VARCHAR NOT NULL,
    phase                 VARCHAR,
    status_reasons        JSON,
    variant               JSON,
    variant_digest        VARCHAR,
    catalog_version       VARCHAR,
    evaluation_plan       JSON,
    created_by            VARCHAR,
    producer_run_id       VARCHAR,
    claim_id              VARCHAR,
    claimed_by            VARCHAR,
    claimed_at            TIMESTAMPTZ,
    claim_expires_at      TIMESTAMPTZ,
    attempts              INTEGER NOT NULL DEFAULT 0,
    last_error            VARCHAR,
    verdict               VARCHAR,
    primary_result_id     VARCHAR,
    replication_verdict   VARCHAR,
    replication_result_id VARCHAR,
    provisional           BOOLEAN,
    provisional_gaps      JSON,
    pr_url                VARCHAR,
    decided_by            VARCHAR,
    decision_reference    VARCHAR,
    decided_at            TIMESTAMPTZ,
    created_at            TIMESTAMPTZ NOT NULL,
    updated_at            TIMESTAMPTZ NOT NULL
)
"""


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    """Create the catalog + lifecycle tables; experiments that predate the loop get a
    NOT_RUNNABLE lifecycle row. Idempotent (IF NOT EXISTS / NOT IN)."""
    for stmt in _DDL.strip().split(";\n"):
        if stmt.strip():
            conn.execute(stmt)
    conn.execute(
        "INSERT INTO experiment_lifecycle (experiment_id, status, status_reasons, attempts, "
        "created_at, updated_at) "
        "SELECT experiment_id, 'NOT_RUNNABLE', ?, 0, recorded_at, recorded_at FROM experiments "
        "WHERE experiment_id NOT IN (SELECT experiment_id FROM experiment_lifecycle)",
        [json.dumps([LEGACY_REASON])],
    )
    # Columns added after the first build of this migration (never deployed): keep files
    # created by that build in step.
    conn.execute("ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS provisional BOOLEAN")
    conn.execute("ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS provisional_gaps JSON")
