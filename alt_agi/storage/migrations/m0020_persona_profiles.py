"""Schema migration 20: persona profiles.

Frozen: never edit — schema changes are new migrations. Imports only the standard
library, duckdb and ``alt_agi.storage.migrations._*`` helpers
(tests/unit/test_migrations_frozen.py).

Columns: identity (persona, category, strategy / setup / style, horizon, universe, side,
decision right, outcome window, implementation), the evidence / skill / lever lists, and the
profile rules (loss limit, hard-stop symbols, always flat into an event, macro-print blackout
minutes). The table is empty after this migration. The ALT-ORB-01 row is written on connect
from ``contracts.profile.BUILTIN_PROFILES``, so the seed stays aligned with the
code and this module does not freeze a copy of the skill or lever lists.
"""

from __future__ import annotations

import duckdb

VERSION = 20
DESCRIPTION = "persona profiles — identity of a trader or investor"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS persona_profiles (
            strategy_id        VARCHAR PRIMARY KEY,
            persona            VARCHAR NOT NULL,
            category           VARCHAR NOT NULL,
            named_strategy     VARCHAR,
            setup              VARCHAR,
            style              VARCHAR,
            horizon            VARCHAR NOT NULL,
            universe           JSON NOT NULL,
            side               VARCHAR,
            decision_right     VARCHAR NOT NULL,
            outcome_window     VARCHAR NOT NULL,
            implementation_id  VARCHAR NOT NULL,
            evidence_types     JSON NOT NULL,
            skill_ids          JSON NOT NULL,
            lever_ids          JSON NOT NULL,
            builtin            BOOLEAN NOT NULL,
            recorded_at        TIMESTAMPTZ NOT NULL,
            loss_limit         DECIMAL(18,2),
            hard_stop_symbols  JSON,
            always_flat        BOOLEAN NOT NULL DEFAULT false,
            macro_blackout_minutes INTEGER
        )
    """)
