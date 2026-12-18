"""Schema migration 4: market-wide public records strategy-neutral (__market__) + point-in-time indexes.

Formerly ``storage/duckdb_database._migration_4_market_wide_and_pit``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

from alt_agi.storage.migrations._helpers import restamp_market_wide

VERSION = 4
DESCRIPTION = "market-wide public records strategy-neutral (__market__) + point-in-time indexes"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    """Strategy-neutral market-wide public records + point-in-time read indexes.

    1. PUBLIC_OBSERVATION MarketRegimeAssessment / PremktScanResult rows written with a
       concrete strategy_id (e.g. ALT-ORB-01) are re-stamped with the reserved
       MARKET_WIDE_STRATEGY_ID, and their content_digest is recomputed, so the
       deploy-day pipeline run (which now writes __market__) finds, supersedes and
       idempotently replays them instead of 409-ing. Quarantined rows are left as-is
       (audit-only). Idempotent: only rows not already stamped are touched.
    2. Indexes for known_at reads: quarantine_log (record_type, record_id) for the
       as-of-known_at source_type join, and intelligence (strategy_id,
       typed_output_type, recorded_at) for strategy-scoped point-in-time listings.
    """
    restamp_market_wide(conn, ("MarketRegimeAssessment", "PremktScanResult"))
    conn.execute("CREATE INDEX IF NOT EXISTS idx_quarantine_type_id ON quarantine_log (record_type, record_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_intel_strategy_type_recorded "
        "ON intelligence (strategy_id, typed_output_type, recorded_at)"
    )
