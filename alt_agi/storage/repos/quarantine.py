"""quarantine_log reads/writes and the snapshot → intelligence quarantine cascade.

Quarantining a snapshot cascades: every intelligence record that cites it in
``input_snapshot_ids`` is reclassified as QUARANTINED_FIXTURE in the same transaction and
gets its own quarantine_log entry (original source_type preserved, reason references the
snapshot). ``quarantined_at`` is supplied by the caller (alt_agi.api.quarantine._now_utc).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from alt_agi.storage.duckdb_database import DuckDatabase

# Kept on the historical logger name (the query used to run in the router).
logger = logging.getLogger("alt_agi.api.quarantine")


@dataclass(frozen=True)
class QuarantineEntry:
    record_id: str
    record_type: str  # "snapshot" | "intelligence"
    reason: str
    original_source_type: str
    note: str
    quarantined_at: datetime


class QuarantineRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def snapshot_source_type(self, snapshot_id: str) -> str | None:
        db = self._db

        def _get_source_type():
            row = db._db.execute("SELECT source_type FROM snapshots WHERE snapshot_id=?", [snapshot_id]).fetchone()
            return row[0] if row else None

        return await db.run_async(_get_source_type)

    async def quarantine(self, entry: QuarantineEntry) -> dict[str, Any]:
        db = self._db
        record_id, record_type, reason = entry.record_id, entry.record_type, entry.reason
        original_source_type, note, now = entry.original_source_type, entry.note, entry.quarantined_at

        def _do() -> dict[str, Any]:
            db._db.execute("BEGIN")
            try:
                existing = db._db.execute(
                    "SELECT record_id FROM quarantine_log WHERE record_id=?", [record_id]
                ).fetchone()
                if existing:
                    db._db.execute("ROLLBACK")
                    return {"result": "already_quarantined", "cascaded_intelligence_ids": []}

                db._db.execute(
                    "INSERT INTO quarantine_log VALUES (?,?,?,?,?,?)",
                    [record_id, record_type, reason, now, original_source_type, note],
                )
                cascaded: list[str] = []
                if record_type == "snapshot":
                    db._db.execute(
                        "UPDATE snapshots SET source_type='QUARANTINED_FIXTURE' WHERE snapshot_id=?",
                        [record_id],
                    )
                    dependents = db._db.execute(
                        """SELECT intelligence_id, source_type FROM intelligence
                       WHERE source_type <> 'QUARANTINED_FIXTURE'
                         AND list_contains(from_json(input_snapshot_ids, '["VARCHAR"]'), ?)""",
                        [record_id],
                    ).fetchall()
                    for intel_id, intel_source_type in dependents:
                        db._db.execute(
                            "UPDATE intelligence SET source_type='QUARANTINED_FIXTURE' WHERE intelligence_id=?",
                            [intel_id],
                        )
                        db._db.execute(
                            "INSERT INTO quarantine_log VALUES (?,?,?,?,?,?)",
                            [
                                intel_id,
                                "intelligence",
                                f"CITES_QUARANTINED_SNAPSHOT {record_id}: {reason}",
                                now,
                                intel_source_type,
                                note,
                            ],
                        )
                        cascaded.append(intel_id)
                elif record_type == "intelligence":
                    db._db.execute(
                        "UPDATE intelligence SET source_type='QUARANTINED_FIXTURE' WHERE intelligence_id=?",
                        [record_id],
                    )
                db._db.execute("COMMIT")
                return {"result": "quarantined", "cascaded_intelligence_ids": cascaded}
            except Exception:
                try:
                    db._db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

        return await db.run_async(_do)

    async def list_log(self) -> list[tuple]:
        """Every quarantine_log row, newest first ([] when the query fails — logged)."""
        db = self._db

        def _do():
            try:
                rows = db._db.execute(
                    "SELECT record_id, record_type, quarantine_reason, quarantined_at, original_source_type, "
                    "quarantine_note FROM quarantine_log ORDER BY quarantined_at DESC"
                ).fetchall()
                return rows
            except Exception as exc:
                logger.error("quarantine_log query failed: %s", exc)
                return []

        return await db.run_async(_do)
