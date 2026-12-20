"""Schema migration 21: strategy live criteria.

Frozen: never edit — schema changes are new migrations. Imports only the standard
library, duckdb and ``alt_agi.storage.migrations._*`` helpers
(tests/unit/test_migrations_frozen.py).

The person's own paper -> live criteria per strategy (``contracts.strategy.LiveCriteria`` as JSON).
"""

from __future__ import annotations

import duckdb

VERSION = 21
DESCRIPTION = "strategy live criteria — the person's own paper-to-live bar per strategy"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_live_criteria (
            strategy_id  VARCHAR PRIMARY KEY,
            criteria     JSON NOT NULL,
            set_by       VARCHAR NOT NULL,
            recorded_at  TIMESTAMPTZ NOT NULL,
            updated_at   TIMESTAMPTZ NOT NULL
        )
    """)
