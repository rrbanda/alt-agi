"""Schema migration 24: product signals — capability-gap ledger + product proposals ledger.

Frozen: never edit — schema changes are new migrations. Imports only the standard
library, duckdb and ``alt_agi.storage.migrations._*`` helpers
(tests/unit/test_migrations_frozen.py).

``agent_capability_gaps``: one row per ``report_capability_gap`` call of an active agent run (what
the agent could not do, why, the run's evidence it cites). ``product_proposals``: one row per
PRODUCT_PROPOSAL AdvisoryAnalysis (the record itself stays in ``intelligence``) with its
normalised hash, grounding result, the owner's decision, the release and the outcome verdict.
Neither table is purged.
"""

from __future__ import annotations

import duckdb

VERSION = 24
DESCRIPTION = "product signals — capability-gap ledger + product proposals ledger"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_capability_gaps (
            gap_id        VARCHAR PRIMARY KEY,      -- gap_<hex>
            run_id        VARCHAR NOT NULL,
            skill         VARCHAR NOT NULL,
            environment   VARCHAR,                  -- the run's account environment
            session_date  VARCHAR,
            principal     VARCHAR,
            what          VARCHAR NOT NULL,
            why           VARCHAR NOT NULL,
            what_hash     VARCHAR NOT NULL,         -- normalised-text hash (the signal group key)
            evidence_ids  JSON NOT NULL DEFAULT '[]',
            recorded_at   TIMESTAMPTZ NOT NULL
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_capability_gaps_hash ON agent_capability_gaps (what_hash, recorded_at)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_capability_gaps_run ON agent_capability_gaps (run_id)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS product_proposals (
            proposal_id        VARCHAR PRIMARY KEY,   -- the PRODUCT_PROPOSAL intelligence_id
            title              VARCHAR NOT NULL,
            proposal_hash      VARCHAR NOT NULL,      -- normalised (signal, key, title) hash
            environment        VARCHAR NOT NULL,
            producer_run_id    VARCHAR,
            produced_by        VARCHAR,
            signal             VARCHAR NOT NULL,
            signal_key         VARCHAR,
            window_days        INTEGER NOT NULL,
            signal_record_ids  JSON NOT NULL DEFAULT '[]',
            baseline           INTEGER,               -- the signal's count over the window before the proposal
            -- OPEN | DUPLICATE | UNGROUNDED | APPROVED | PARKED | REJECTED | RELEASED
            status             VARCHAR NOT NULL,
            problems           JSON NOT NULL DEFAULT '[]',
            duplicate_of       VARCHAR,
            previously_rejected JSON,
            occurrences        INTEGER NOT NULL DEFAULT 1,
            decision           VARCHAR,
            decision_reason    VARCHAR,
            decided_by         VARCHAR,
            decided_at         TIMESTAMPTZ,
            release_ref        VARCHAR,
            released_by        VARCHAR,
            released_at        TIMESTAMPTZ,
            outcome            JSON,                  -- {verdict, before, after, windows} once the window closed
            proposed_at        TIMESTAMPTZ NOT NULL,  -- the record's recorded_at
            recorded_at        TIMESTAMPTZ NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_product_proposals_hash ON product_proposals (proposal_hash)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_product_proposals_status ON product_proposals (status)")
