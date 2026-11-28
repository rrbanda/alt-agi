"""Snapshot publication and retrieval."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Query

from alt_agi.api.auth import require_token
from alt_agi.storage.database import get_db
from alt_agi.storage.repositories import SnapshotRepo

router = APIRouter(prefix="/v1/snapshots", tags=["snapshots"])


def _repo() -> SnapshotRepo:
    return SnapshotRepo(get_db())


@router.post("", status_code=201)
async def create_snapshot(
    body: dict[str, Any],
    request: Request,
    _auth=Depends(require_token),
) -> dict:
    snapshot_id = body.get("snapshot_id")
    if not snapshot_id:
        raise HTTPException(status_code=422, detail="snapshot_id required")

    required = ["snapshot_type", "content_digest", "observed_at", "available_at",
                "quality", "payload"]
    missing = [f for f in required if f not in body]
    if missing:
        raise HTTPException(status_code=422, detail=f"Missing fields: {missing}")

    context = body.get("context", {})
    source_type = context.get("source_type", "")

    row = {
        "snapshot_id": snapshot_id,
        "snapshot_type": body["snapshot_type"],
        "installation_id": context.get("installation_id", ""),
        "environment": context.get("environment", ""),
        "account_ref": context.get("account_ref", ""),
        "strategy_id": context.get("strategy_id", ""),
        "strategy_version": context.get("strategy_version", ""),
        "config_digest": context.get("config_digest", ""),
        "session_id": context.get("session_id"),
        "session_date": context.get("session_date"),
        "data_feed": context.get("data_feed", ""),
        "source_type": source_type,
        "quality": body["quality"],
        "content_digest": body["content_digest"],
        "observed_at": body["observed_at"],
        "available_at": body["available_at"],
        "payload_json": json.dumps(body["payload"], default=str),
        "limitations_json": json.dumps(body.get("limitations", [])),
        "source_ref": body.get("source_ref", ""),
    }

    repo = _repo()
    result = await repo.insert(row)
    if result == "exists":
        existing = await repo.get_by_id(snapshot_id)
        return {"created": False, "snapshot_id": snapshot_id, "snapshot": existing}
    return {"created": True, "snapshot_id": snapshot_id}


@router.get("")
async def list_snapshots(
    snapshot_type: str | None = Query(None),
    source_type: str | None = Query(None),
    strategy_id: str | None = Query(None),
    session_date: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _auth=Depends(require_token),
) -> dict:
    repo = _repo()
    rows = await repo.list(
        snapshot_type=snapshot_type,
        source_type=source_type,
        strategy_id=strategy_id,
        session_date=session_date,
        limit=limit,
        offset=offset,
    )
    return {"items": rows, "count": len(rows), "offset": offset, "limit": limit}


@router.get("/{snapshot_id}")
async def get_snapshot(snapshot_id: str, _auth=Depends(require_token)) -> dict:
    repo = _repo()
    row = await repo.get_by_id(snapshot_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Snapshot {snapshot_id!r} not found")
    return row
