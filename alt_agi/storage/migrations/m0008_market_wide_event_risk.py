"""Schema migration 8: EventCalendar / EligibilityAssessment market-wide (__market__).

Formerly ``storage/duckdb_database._migration_8_market_wide_event_risk``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

from alt_agi.storage.migrations._helpers import restamp_market_wide

VERSION = 8
DESCRIPTION = "EventCalendar / EligibilityAssessment market-wide (__market__)"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    """EventCalendar / EligibilityAssessment became market-wide typed outputs: re-stamp
    any PUBLIC_OBSERVATION row written with a concrete strategy_id as __market__ (the
    pipeline already wrote them as __market__, so this normally touches nothing)."""
    restamp_market_wide(conn, ("EventCalendar", "EligibilityAssessment"))
