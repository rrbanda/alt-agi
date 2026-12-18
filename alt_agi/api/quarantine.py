"""Quarantine API — corrects mislabeled or invalid observations.

Snapshots and intelligence records that fail provenance verification
are reclassified and excluded from operational consumption without deletion.
Historical audit is preserved.

Quarantining a snapshot cascades: every intelligence record that cites it in
``input_snapshot_ids`` is derived from bad input, so it is reclassified as
QUARANTINED_FIXTURE in the same transaction and gets its own quarantine_log
entry (original source_type preserved, reason references the snapshot).
"""

from __future__ import annotations

from datetime import datetime, UTC
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from alt_agi.contracts.core import SourceType
from alt_agi.contracts.errors import NotFound
from alt_agi.api.auth import require_token
from alt_agi.storage.duckdb_database import get_duck

router = APIRouter(prefix="/v1/quarantine", tags=["quarantine"])

_KNOWN_PRODUCTION_INSTALLATIONS: set[str] = set()  # populated from config


def _now_utc() -> datetime:
    return datetime.now(UTC)


async def _quarantine_record(
    record_id: str,
    record_type: str,
    reason: str,
    original_source_type: str,
    note: str = "",
) -> dict[str, Any]:
    db = get_duck()

    def _do():
        db._db.execute("BEGIN")
        try:
            existing = db._db.execute("SELECT record_id FROM quarantine_log WHERE record_id=?", [record_id]).fetchone()
            if existing:
                db._db.execute("ROLLBACK")
                return {"result": "already_quarantined", "cascaded_intelligence_ids": []}

            now = _now_utc()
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


@router.post("/snapshots/{snapshot_id}")
async def quarantine_snapshot(
    snapshot_id: str,
    body: dict[str, Any],
    _auth=Depends(require_token),
) -> dict:
    """Reclassify a snapshot as QUARANTINED_FIXTURE with an auditable reason.

    Original record preserved. Excluded from operational retrieval.
    """
    reason = body.get("reason", "")
    note = body.get("note", "")
    if not reason:
        raise HTTPException(status_code=422, detail="reason required")

    db = get_duck()

    def _get_source_type():
        row = db._db.execute("SELECT source_type FROM snapshots WHERE snapshot_id=?", [snapshot_id]).fetchone()
        return row[0] if row else None

    orig = await db.run_async(_get_source_type)
    if orig is None:
        raise NotFound(detail=f"Snapshot {snapshot_id!r} not found")

    outcome = await _quarantine_record(snapshot_id, "snapshot", reason, orig, note)
    return {
        "snapshot_id": snapshot_id,
        "result": outcome["result"],
        "original_source_type": orig,
        "new_source_type": SourceType.QUARANTINED_FIXTURE.value,
        "cascaded_intelligence_ids": outcome["cascaded_intelligence_ids"],
    }


@router.get("/log")
async def list_quarantine_log(
    _auth=Depends(require_token),
) -> dict:
    """List all quarantined records for audit."""
    db = get_duck()

    def _do():
        try:
            rows = db._db.execute(
                "SELECT record_id, record_type, quarantine_reason, quarantined_at, original_source_type, quarantine_note FROM quarantine_log ORDER BY quarantined_at DESC"
            ).fetchall()
            return rows
        except Exception as exc:
            import logging as _logging

            _logging.getLogger(__name__).error("quarantine_log query failed: %s", exc)
            return []

    rows = await db.run_async(_do)
    return {
        "items": [
            {
                "record_id": r[0],
                "record_type": r[1],
                "quarantine_reason": r[2],
                "quarantined_at": r[3].isoformat() if isinstance(r[3], datetime) else str(r[3]),
                "original_source_type": r[4],
                "quarantine_note": r[5],
            }
            for r in rows
        ],
        "count": len(rows),
    }
