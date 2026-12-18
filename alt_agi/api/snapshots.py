"""Snapshot publication and retrieval — thin HTTP adapter over ``alt_agi.services.snapshots``."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from alt_agi.api.auth import require_token
from alt_agi.services import snapshots as snap_svc
from alt_agi.services.intelligence import parse_known_at
from alt_agi.services.snapshots import (  # re-exported: back-compat for callers/tests
    payload_session_date,
    resolve_session_date,
    snapshot_repo as _repo,
    snapshot_row,
    validate_snapshot as _validate_snapshot,
)

__all__ = ["_repo", "_validate_snapshot", "payload_session_date", "resolve_session_date", "router", "snapshot_row"]

router = APIRouter(prefix="/v1/snapshots", tags=["snapshots"])


@router.post("", status_code=201)
async def create_snapshot(
    body: dict[str, Any],
    _auth=Depends(require_token),
) -> dict:
    return await snap_svc.create_snapshot(body, _auth)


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
    trusted_candidate_producers: bool = Query(
        False,
        description="true → only snapshots produced by a trusted CANDIDATES producer "
        "(ALT_AGI_CANDIDATE_SNAPSHOT_PRODUCERS, the pipeline principal, admins; "
        "pre-migration legacy rows) — filtered before limit (pipeline polling).",
    ),
    _auth=Depends(require_token),
) -> dict:
    """List snapshots (newest recorded first) with environment isolation.

    known_at replays the snapshot store as a reader saw it at that instant.
    """
    q = snap_svc.SnapshotQuery(
        snapshot_type=snapshot_type,
        source_type=source_type,
        strategy_id=strategy_id,
        session_date=session_date,
        environment=environment,
        exclude_fixtures=exclude_fixtures,
        known_at=parse_known_at(known_at),
        limit=limit,
        offset=offset,
        trusted_candidate_producers=trusted_candidate_producers,
    )
    return await snap_svc.list_snapshots(q)


@router.get("/{snapshot_id}")
async def get_snapshot(snapshot_id: str, _auth=Depends(require_token)) -> dict:
    return await snap_svc.get_snapshot(snapshot_id, _auth)
