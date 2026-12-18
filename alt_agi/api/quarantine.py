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
from alt_agi.storage.repos.quarantine import QuarantineEntry, QuarantineRepo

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
    entry = QuarantineEntry(record_id, record_type, reason, original_source_type, note, _now_utc())
    return await QuarantineRepo(get_duck()).quarantine(entry)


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

    orig = await QuarantineRepo(get_duck()).snapshot_source_type(snapshot_id)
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
    rows = await QuarantineRepo(get_duck()).list_log()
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
