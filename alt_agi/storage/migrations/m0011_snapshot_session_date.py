"""Schema migration 11: snapshots.session_date from payload (TRADE_OUTCOME/EXECUTIONS/PERFORMANCE); agent_runs.outcome.

Formerly ``storage/duckdb_database._migration_11_snapshot_session_date``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

VERSION = 11
DESCRIPTION = "snapshots.session_date from payload (TRADE_OUTCOME/EXECUTIONS/PERFORMANCE); agent_runs.outcome"


# Post-session snapshot types whose payload ``session_date`` names the session they describe.
SESSION_DATE_INFERRED_TYPES = frozenset({"TRADE_OUTCOME", "EXECUTIONS", "PERFORMANCE"})


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    """Backfill snapshots.session_date from the payload's ISO session_date where NULL.

    alt-backend's orb_eod published TRADE_OUTCOME without context.session_date, so the
    debrief's session-scoped reads never found them. POST /v1/snapshots now infers the
    date from ``payload.session_date`` for the post-session types only
    (``SESSION_DATE_INFERRED_TYPES``: TRADE_OUTCOME, EXECUTIONS, PERFORMANCE); this
    applies the same rule to stored rows. The canonical digest is NOT recomputed: an
    inferred date is excluded from the digest at insert time too, so replays stay
    idempotent. Idempotent (NULLs only).
    """
    types = sorted(SESSION_DATE_INFERRED_TYPES)
    # S608: composed from fixed internal SQL fragments; every value is bound.
    conn.execute(
        r"""
        UPDATE snapshots
           SET session_date = json_extract_string(payload, '$.session_date')
         WHERE session_date IS NULL
           AND snapshot_type IN ("""  # noqa: S608
        + ", ".join("?" for _ in types)
        + r""")
           AND regexp_full_match(coalesce(json_extract_string(payload, '$.session_date'), ''),
                                 '\d{4}-\d{2}-\d{2}')
           AND try_cast(json_extract_string(payload, '$.session_date') AS DATE) IS NOT NULL
    """,
        types,
    )
    # Agent-run outcome (published | no_op) — a run may legitimately end with "nothing to
    # review" when the relevant reads returned zero rows (agent_tier/service.py).
    conn.execute("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS outcome VARCHAR")
    conn.execute("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS outcome_detail JSON")
