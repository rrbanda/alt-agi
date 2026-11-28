"""Backend import endpoint — contacts only explicitly configured backend locations."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from alt_agi.api.auth import require_token
from alt_agi.adapters.backend import BackendAdapter, BackendUnavailableError
from alt_agi.config import settings
from alt_agi.storage.database import get_db
from alt_agi.storage.repositories import SnapshotRepo

router = APIRouter(prefix="/v1/import", tags=["import"])


@router.post("/backend")
async def import_from_backend(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Import snapshots from the configured backend intelligence export interface.

    Backend integration is PENDING — endpoints do not yet exist in alt-backend.
    """
    if not settings.BACKEND_BASE_URL:
        raise HTTPException(
            status_code=503,
            detail="BACKEND_BASE_URL not configured — backend integration pending",
        )

    adapter = BackendAdapter()
    available = await adapter.is_available()
    if not available:
        raise HTTPException(
            status_code=503,
            detail="Backend intelligence export interface unavailable — integration pending",
        )

    snapshot_type = body.get("snapshot_type")
    session_date = body.get("session_date")

    try:
        snapshots = await adapter.list_snapshots(
            snapshot_type=snapshot_type, session_date=session_date
        )
    except BackendUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    repo = SnapshotRepo(get_db())
    imported = 0
    skipped = 0
    for snap in snapshots:
        snap_id = snap.get("snapshot_id")
        if not snap_id:
            continue
        try:
            context = snap.get("context", {})
            row = {
                "snapshot_id": snap_id,
                "snapshot_type": snap.get("snapshot_type", ""),
                "installation_id": context.get("installation_id", ""),
                "environment": context.get("environment", ""),
                "account_ref": context.get("account_ref", ""),
                "strategy_id": context.get("strategy_id", ""),
                "strategy_version": context.get("strategy_version", ""),
                "config_digest": context.get("config_digest", ""),
                "session_id": context.get("session_id"),
                "session_date": context.get("session_date"),
                "data_feed": context.get("data_feed", ""),
                "source_type": context.get("source_type", ""),
                "quality": snap.get("quality", "PARTIAL"),
                "content_digest": snap.get("content_digest", ""),
                "observed_at": snap.get("observed_at", ""),
                "available_at": snap.get("available_at", ""),
                "payload_json": json.dumps(snap.get("payload", {}), default=str),
                "limitations_json": json.dumps(snap.get("limitations", [])),
                "source_ref": snap.get("source_ref", "backend"),
            }
            result = await repo.insert(row)
            if result == "created":
                imported += 1
            else:
                skipped += 1
        except Exception:
            skipped += 1

    return {"imported": imported, "skipped": skipped, "total": len(snapshots)}
