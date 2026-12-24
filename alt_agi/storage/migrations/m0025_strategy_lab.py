"""Schema migration 25: Strategy Lab (spec 0017) — knowledge catalog, ideas, specs and trials.

Frozen: never edit — schema changes are new migrations. Imports only the standard
library, duckdb and ``alt_agi.storage.migrations._*`` helpers
(tests/unit/test_migrations_frozen.py).

``lab_knowledge``: one immutable row per published catalog version (the runner's PUT).
``lab_ideas``: one row per idea with its state, the intake (LabIdea) and the latest research
report. ``lab_specs``: an idea's StrategySpec; approved once, then immutable (digest + time), with
the codegen handoff (issue, PR, commit). ``lab_trials``: one row per trial step (development,
holdout) with its claim lease and the runner's result. Nothing is purged.
"""

from __future__ import annotations

import duckdb

VERSION = 25
DESCRIPTION = "strategy lab — knowledge catalog, ideas, specs, trials"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS lab_knowledge (
            version       VARCHAR PRIMARY KEY,
            catalog       JSON NOT NULL,
            published_by  VARCHAR NOT NULL,
            published_at  TIMESTAMPTZ NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS lab_ideas (
            idea_id         VARCHAR PRIMARY KEY,      -- idea_<hex>
            state           VARCHAR NOT NULL,
            title           VARCHAR NOT NULL,
            idea            JSON NOT NULL,            -- LabIdea
            research        JSON,                     -- latest LabResearchReport
            research_run_id VARCHAR,
            reported_state  VARCHAR,                  -- the state @quant last reported
            report_run_id   VARCHAR,                  -- the strategy-report run that reported it
            created_by      VARCHAR NOT NULL,
            producer_run_id VARCHAR,
            created_at      TIMESTAMPTZ NOT NULL,
            updated_at      TIMESTAMPTZ NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lab_ideas_state ON lab_ideas (state, updated_at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS lab_specs (
            spec_id         VARCHAR PRIMARY KEY,      -- spec_<hex>
            idea_id         VARCHAR NOT NULL,
            digest          VARCHAR NOT NULL,
            spec            JSON NOT NULL,            -- StrategySpec document
            status          VARCHAR NOT NULL,         -- APPROVED (only approved specs are stored)
            approved_by     VARCHAR NOT NULL,
            approved_at     TIMESTAMPTZ NOT NULL,
            producer_run_id VARCHAR,
            issue_url       VARCHAR,
            pr_url          VARCHAR,
            commit_sha      VARCHAR
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_lab_specs_idea ON lab_specs (idea_id)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS lab_trials (
            trial_id     VARCHAR PRIMARY KEY,         -- trial_<hex>
            spec_id      VARCHAR NOT NULL,
            step         VARCHAR NOT NULL,            -- development | holdout
            status       VARCHAR NOT NULL,            -- QUEUED | CLAIMED | DONE
            lease_id     VARCHAR,
            claimed_by   VARCHAR,
            claimed_at   TIMESTAMPTZ,
            attempts     INTEGER NOT NULL DEFAULT 0,
            passed       BOOLEAN,
            result       JSON,
            created_at   TIMESTAMPTZ NOT NULL,
            finished_at  TIMESTAMPTZ
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_lab_trials_step ON lab_trials (spec_id, step)")
