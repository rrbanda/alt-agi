"""Snapshot publication and retrieval — DuckDB backed, canonical response."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Query
from pydantic import ValidationError

from alt_agi.api.auth import enforce_record_access, require_token
from alt_agi.api.provenance import forbid_agent_principal
from alt_agi.contracts.core import SnapshotType, SourceSnapshot
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import (
    ENVIRONMENT_BOUND_SOURCE_TYPES,
    ConflictError,
    SnapshotRepo,
    isolation_description,
)

router = APIRouter(prefix="/v1/snapshots", tags=["snapshots"])

_VALID_SNAPSHOT_TYPES = {t.value for t in SnapshotType}
_VALID_QUALITY = {"COMPLETE", "PARTIAL", "UNAVAILABLE"}
_VALID_SOURCE_TYPES = {
    "LIVE_ACTUAL", "PAPER_ACTUAL", "HISTORICAL_REPLAY",
    "SHADOW_SIMULATION", "PUBLIC_OBSERVATION",
    "SYNTHETIC_FIXTURE", "QUARANTINED_FIXTURE",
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
    required_env = ENVIRONMENT_BOUND_SOURCE_TYPES.get(ctx.get("source_type") or "")
    if required_env and ctx.get("environment") != required_env:
        errors.append(
            f"context.source_type {ctx.get('source_type')} requires context.environment="
            f"{required_env!r}, got {ctx.get('environment')!r}"
        )
    if "payload" not in body:
        errors.append("payload required")
    if not errors:
        # Contract-model validation (enum values, tz-aware timestamps, ordering).
        # content_digest is server-computed, so a placeholder satisfies the model.
        candidate = {**body, "source_ref": body.get("source_ref") or "",
                     "content_digest": body.get("content_digest") or ""}
        try:
            SourceSnapshot.model_validate(candidate)
        except ValidationError as exc:
            for e in exc.errors():
                loc = ".".join(str(part) for part in e["loc"])
                errors.append(f"{loc}: {e['msg']}" if loc else e["msg"])
    return errors


def _repo() -> SnapshotRepo:
    return SnapshotRepo(get_duck())


@router.post("", status_code=201)
async def create_snapshot(
    body: dict[str, Any],
    request: Request,
    _auth=Depends(require_token),
) -> dict:
    forbid_agent_principal(_auth, "snapshots (observations)")
    errors = _validate_snapshot(body)
    _ctx = body.get("context") if isinstance(body.get("context"), dict) else {}
    enforce_record_access(_auth, _ctx.get("source_type"), _ctx.get("environment"))
    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors})

    snapshot_id = body["snapshot_id"]
    context = body.get("context", {})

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
        "source_type": context.get("source_type", ""),
        "quality": body["quality"],
        # Producer digest (opaque, optional). The canonical digest used for
        # idempotency is always computed server-side by the repository.
        "content_digest": body.get("content_digest") or "",
        "observed_at": body["observed_at"],
        "available_at": body["available_at"],
        "payload": body["payload"],
        "limitations": body.get("limitations", []),
        "source_ref": body.get("source_ref", ""),
    }

    repo = _repo()
    try:
        result = await repo.insert(row)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    stored = await repo.get_by_id(snapshot_id)
    if result == "exists":
        return {"created": False, "snapshot_id": snapshot_id, "snapshot": stored,
                "canonical_digest": stored.get("canonical_digest") if stored else None}
    return {
        "created": True,
        "snapshot_id": snapshot_id,
        "canonical_digest": stored.get("canonical_digest") if stored else None,
        "content_digest": stored.get("content_digest") if stored else None,
    }


@router.get("")
async def list_snapshots(
    snapshot_type: str | None = Query(None),
    source_type: str | None = Query(None),
    strategy_id: str | None = Query(None),
    session_date: str | None = Query(None),
    environment: str | None = Query(
        None,
        description="paper | live. PAPER_ACTUAL only for paper, LIVE_ACTUAL only for live; "
                    "PUBLIC_OBSERVATION always. Omitted → PUBLIC_OBSERVATION only (fail closed).",
    ),
    exclude_fixtures: bool = Query(True, description="false → also return research/fixture snapshots"),
    known_at: str | None = Query(
        None,
        description="Point-in-time read (ISO-8601, tz-aware): only snapshots with server "
                    "recorded_at <= known_at, isolated by the source_type in force then "
                    "(a quarantine logged after known_at does not hide them). Omitted → current state.",
    ),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _auth=Depends(require_token),
) -> dict:
    """List snapshots (newest recorded first) with environment isolation.

    known_at replays the snapshot store as a reader saw it at that instant.
    """
    from alt_agi.api.intelligence import parse_known_at  # noqa: PLC0415

    known = parse_known_at(known_at)
    repo = _repo()
    rows = await repo.list(
        known_at=known,
        snapshot_type=snapshot_type,
        source_type=source_type,
        strategy_id=strategy_id,
        session_date=session_date,
        environment=environment,
        exclude_fixtures=exclude_fixtures,
        limit=limit,
        offset=offset,
    )
    return {
        "items": rows,
        "count": len(rows),
        "offset": offset,
        "limit": limit,
        "has_more": len(rows) == limit,
        "known_at": known.isoformat() if known else None,
        "isolation": isolation_description(environment, exclude_fixtures),
    }


@router.get("/{snapshot_id}")
async def get_snapshot(snapshot_id: str, _auth=Depends(require_token)) -> dict:
    repo = _repo()
    row = await repo.get_by_id(snapshot_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Snapshot {snapshot_id!r} not found")
    ctx = row.get("context") or {}
    enforce_record_access(_auth, ctx.get("source_type"), ctx.get("environment"))
    return row
