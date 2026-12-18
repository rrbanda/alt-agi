"""Rows behind the premarket freshness report (alt_agi.ops.freshness)."""

from __future__ import annotations

from typing import Any


async def session_rows(
    db: Any, session_date: str, typed_output_types: list[str], operational: list[str]
) -> tuple[list[tuple], list[tuple]]:
    """(intelligence rows of the expected types, CANDIDATES snapshot rows) recorded for the
    session among ``operational`` source types, oldest first."""
    ph_t = ",".join("?" * len(typed_output_types))
    ph_s = ",".join("?" * len(operational))

    def _do():
        intel = db._db.execute(
            f"""SELECT intelligence_id, typed_output_type, status, epoch(recorded_at),
                       json_extract_string(metrics, '$.scan_slot'),
                       json_extract_string(typed_output, '$.candidate_snapshot_id'),
                       json_extract_string(typed_output, '$.candidate_content_digest'),
                       environment, strategy_id, model_id
                FROM intelligence
                WHERE session_date = ? AND typed_output_type IN ({ph_t}) AND source_type IN ({ph_s})
                ORDER BY recorded_at""",  # noqa: S608 — placeholders only
            [session_date, *typed_output_types, *operational],
        ).fetchall()
        snaps = db._db.execute(
            f"""SELECT snapshot_id, content_digest, epoch(recorded_at), environment, strategy_id
                FROM snapshots
                WHERE session_date = ? AND snapshot_type = 'CANDIDATES' AND source_type IN ({ph_s})
                ORDER BY recorded_at""",  # noqa: S608 — placeholders only
            [session_date, *operational],
        ).fetchall()
        return intel, snaps

    return await db.run_async(_do)
