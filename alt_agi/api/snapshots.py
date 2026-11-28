"""Snapshot publication and retrieval — enforces v1 contract fields."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Query

from alt_agi.api.auth import require_token
from alt_agi.storage.database import get_db
from alt_agi.storage.repositories import SnapshotRepo

router = APIRouter(prefix="/v1/snapshots", tags=["snapshots"])

_VALID_SNAPSHOT_TYPES = {
    "SESSION", "MARKET", "CANDIDATES", "PORTFOLIO",
    "EXECUTIONS", "PERFORMANCE", "NEWS", "RESEARCH",
    "DECISION", "TRADE_OUTCOME",
}
_VALID_QUALITY = {"COMPLETE", "PARTIAL", "UNAVAILABLE"}
_VALID_SOURCE_TYPES = {
    "PAPER_ACTUAL", "HISTORICAL_REPLAY", "SHADOW_SIMULATION",
    "PUBLIC_OBSERVATION", "SYNTHETIC_FIXTURE",
}


def _parse_ts(v: str) -> datetime:
    """Parse ISO 8601 timestamp, handling both +00:00 and Z suffix."""
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


def _validate_snapshot(body: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if not body.get("snapshot_id"):
        errors.append("snapshot_id required")
    if body.get("snapshot_type") not in _VALID_SNAPSHOT_TYPES:
        errors.append(f"snapshot_type must be one of {sorted(_VALID_SNAPSHOT_TYPES)}")
    if body.get("quality") not in _VALID_QUALITY:
        errors.append(f"quality must be one of {sorted(_VALID_QUALITY)}")
    for ts_field in ("observed_at", "available_at"):
        v = body.get(ts_field)
        if not v:
            errors.append(f"{ts_field} required")
            continue
        try:
            ts = _parse_ts(v)
            if ts.tzinfo is None:
                errors.append(f"{ts_field} must be timezone-aware")
        except (ValueError, TypeError):
            errors.append(f"{ts_field} must be ISO 8601 timestamp")
    # Validate available_at >= observed_at
    obs = body.get("observed_at")
    avail = body.get("available_at")
    if obs and avail:
        try:
            if _parse_ts(avail) < _parse_ts(obs):
                errors.append("available_at cannot be before observed_at")
        except (ValueError, TypeError):
            pass
    ctx = body.get("context") or {}
    for ctx_field in ("installation_id", "environment", "account_ref", "strategy_id",
                      "strategy_version", "config_digest", "data_feed", "source_type"):
        if not ctx.get(ctx_field):
            errors.append(f"context.{ctx_field} required")
    if ctx.get("source_type") not in _VALID_SOURCE_TYPES and ctx.get("source_type"):
        errors.append(f"context.source_type must be one of {sorted(_VALID_SOURCE_TYPES)}")
    return errors


def _row_to_response(row: dict) -> dict:
    """Convert DB row to public API response (no raw JSON strings leaked)."""
    result = dict(row)
    for field in ("payload_json", "limitations_json", "input_snapshot_ids_json",
                  "evidence_json", "findings_json", "metrics_json", "typed_output_json"):
        if field in result:
            try:
                result[field] = json.loads(result[field])
            except (json.JSONDecodeError, TypeError):
                pass
    return result


def _repo() -> SnapshotRepo:
    return SnapshotRepo(get_db())


@router.post("", status_code=201)
async def create_snapshot(
    body: dict[str, Any],
    request: Request,
    _auth=Depends(require_token),
) -> dict:
    errors = _validate_snapshot(body)
    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors})
    if "payload" not in body:
        raise HTTPException(status_code=422, detail={"errors": ["payload required"]})

    context = body.get("context", {})
    source_type = context.get("source_type", "")

    snapshot_id = body["snapshot_id"]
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
        return {"created": False, "snapshot_id": snapshot_id, "snapshot": _row_to_response(existing) if existing else None}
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
    return {"items": [_row_to_response(r) for r in rows], "count": len(rows), "offset": offset, "limit": limit}


@router.get("/{snapshot_id}")
async def get_snapshot(snapshot_id: str, _auth=Depends(require_token)) -> dict:
    repo = _repo()
    row = await repo.get_by_id(snapshot_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Snapshot {snapshot_id!r} not found")
    return _row_to_response(row)
