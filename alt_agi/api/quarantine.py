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

from fastapi import APIRouter, Depends

from alt_agi.api.auth import require_token
from alt_agi.services import quarantine as quarantine_svc

router = APIRouter(prefix="/v1/quarantine", tags=["quarantine"])


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _clock() -> datetime:
    """quarantined_at source, resolved at call time (tests patch ``_now_utc``)."""
    return _now_utc()


@router.post("/snapshots/{snapshot_id}")
async def quarantine_snapshot(
    snapshot_id: str,
    body: dict[str, Any],
    _auth=Depends(require_token),
) -> dict:
    """Reclassify a snapshot as QUARANTINED_FIXTURE with an auditable reason.

    Original record preserved. Excluded from operational retrieval.
    """
    cmd = quarantine_svc.QuarantineSnapshot.from_body(snapshot_id, body, _clock)
    return await quarantine_svc.quarantine_snapshot(cmd)


@router.get("/log")
async def list_quarantine_log(
    _auth=Depends(require_token),
) -> dict:
    """List all quarantined records for audit."""
    return await quarantine_svc.quarantine_log()
