# ruff: noqa: B905 — frozen verbatim copy; a lint fix would edit released migration code.
"""Shared, frozen helpers for the data migrations (4 and 8). Imports nothing from
alt_agi outside ``alt_agi.storage.migrations``."""

from __future__ import annotations

import duckdb

from alt_agi.storage.migrations._digests_v1 import intelligence_digest

# contracts.core.MARKET_WIDE_STRATEGY_ID as of schema 18 (frozen copy).
MARKET_WIDE_STRATEGY_ID = "__market__"


def restamp_market_wide(conn: duckdb.DuckDBPyConnection, typed_output_types) -> None:
    """Re-stamp PUBLIC_OBSERVATION rows of ``typed_output_types`` with __market__ and
    recompute their content_digest. Idempotent (only unstamped rows are touched)."""
    types = sorted(typed_output_types)
    placeholders = ",".join("?" * len(types))
    # S608: only ? placeholders are interpolated.
    cur = conn.execute(
        f"SELECT * FROM intelligence WHERE source_type='PUBLIC_OBSERVATION' "  # noqa: S608
        f"AND typed_output_type IN ({placeholders}) AND strategy_id <> ?",
        [*types, MARKET_WIDE_STRATEGY_ID],
    )
    cols = [d[0] for d in cur.description]
    for r in cur.fetchall():
        row = dict(zip(cols, r))
        row["strategy_id"] = MARKET_WIDE_STRATEGY_ID
        conn.execute(
            "UPDATE intelligence SET strategy_id=?, content_digest=? WHERE intelligence_id=?",
            [MARKET_WIDE_STRATEGY_ID, intelligence_digest(row), row["intelligence_id"]],
        )
