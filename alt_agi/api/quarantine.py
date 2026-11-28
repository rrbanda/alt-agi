"""Quarantine API — corrects mislabeled or invalid observations.

Snapshots and intelligence records that fail provenance verification
are reclassified and excluded from operational consumption without deletion.
Historical audit is preserved.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from alt_agi.api.auth import require_token
from alt_agi.storage.duckdb_database import get_duck

router = APIRouter(prefix="/v1/quarantine", tags=["quarantine"])

_KNOWN_PRODUCTION_INSTALLATIONS = set()  # populated from config


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


async def _quarantine_record(
    record_id: str,
    record_type: str,
    reason: str,
    original_source_type: str,
    note: str = "",
) -> None:
    db = get_duck()

    def _do():
        # Create quarantine_log if not exists
        db._db.execute("""
            CREATE TABLE IF NOT EXISTS quarantine_log (
                record_id        VARCHAR NOT NULL,
                record_type      VARCHAR NOT NULL,
                quarantine_reason VARCHAR NOT NULL,
                quarantined_at   TIMESTAMPTZ NOT NULL,
                original_source_type VARCHAR,
                quarantine_note  VARCHAR
            )
        """)
        # Check already quarantined
        existing = db._db.execute(
            "SELECT record_id FROM quarantine_log WHERE record_id=?", [record_id]
        ).fetchone()
        if existing:
            return "already_quarantined"

        db._db.execute(
            "INSERT INTO quarantine_log VALUES (?,?,?,?,?,?)",
            [record_id, record_type, reason, _now_utc(), original_source_type, note],
        )
        # Update source_type to QUARANTINED_FIXTURE
        if record_type == "snapshot":
            db._db.execute(
                "UPDATE snapshots SET source_type='QUARANTINED_FIXTURE' WHERE snapshot_id=?",
                [record_id],
            )
        elif record_type == "intelligence":
            db._db.execute(
                "UPDATE intelligence SET source_type='QUARANTINED_FIXTURE' WHERE intelligence_id=?",
                [record_id],
            )
        return "quarantined"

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
        row = db._db.execute(
            "SELECT source_type FROM snapshots WHERE snapshot_id=?", [snapshot_id]
        ).fetchone()
        return row[0] if row else None

    orig = await db.run_async(_get_source_type)
    if orig is None:
        raise HTTPException(status_code=404, detail=f"Snapshot {snapshot_id!r} not found")

    result = await _quarantine_record(
        snapshot_id, "snapshot", reason, orig, note
    )
    return {
        "snapshot_id": snapshot_id,
        "result": result,
        "original_source_type": orig,
        "new_source_type": "QUARANTINED_FIXTURE",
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
        except Exception:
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
