"""Intelligence record publication and retrieval."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from alt_agi.api.auth import require_token
from alt_agi.storage.database import get_db
from alt_agi.storage.repositories import IntelligenceRepo, SnapshotRepo


def _parse_ts(v: str) -> datetime:
    """Parse ISO 8601 timestamp, handling both +00:00 and Z suffix."""
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


def _row_to_response(row: dict) -> dict:
    """Convert DB row to public API response (no raw JSON strings leaked)."""
    result = dict(row)
    for field in ("input_snapshot_ids_json", "evidence_json", "findings_json",
                  "metrics_json", "typed_output_json", "limitations_json"):
        if field in result:
            try:
                result[field] = json.loads(result[field])
            except (json.JSONDecodeError, TypeError):
                pass
    return result

router = APIRouter(prefix="/v1/intelligence", tags=["intelligence"])

_VALID_TYPED_OUTPUT_TYPES = {
    "MarketRegimeAssessment",
    "CatalystAssessment",
    "CandidateRanking",
    "PortfolioContext",
    "StrategyProfileRecommendation",
    "ExecutionProfileRecommendation",
    "ExperimentResult",
    "PerformanceEvaluation",
    "",
}


def _intel_repo() -> IntelligenceRepo:
    return IntelligenceRepo(get_db())


def _snap_repo() -> SnapshotRepo:
    return SnapshotRepo(get_db())


def _validate_record(body: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for f in ["intelligence_id", "skill_name", "as_of", "valid_until", "status"]:
        if not body.get(f):
            errors.append(f"Missing required field: {f}")

    as_of_dt: datetime | None = None
    as_of = body.get("as_of", "")
    valid_until = body.get("valid_until", "")
    if as_of and valid_until:
        try:
            ao = _parse_ts(as_of)
            vu = _parse_ts(valid_until)
            if ao.tzinfo is None or vu.tzinfo is None:
                errors.append("as_of and valid_until must be timezone-aware")
            elif vu <= ao:
                errors.append("valid_until must be after as_of")
            else:
                as_of_dt = ao
        except ValueError:
            errors.append("as_of and valid_until must be ISO 8601 timestamps")

    status = body.get("status", "")
    if status not in ("COMPLETE", "INSUFFICIENT_DATA"):
        errors.append(f"status must be COMPLETE or INSUFFICIENT_DATA, got {status!r}")

    tot = body.get("typed_output_type", "")
    if tot not in _VALID_TYPED_OUTPUT_TYPES:
        errors.append(f"Unsupported typed_output_type: {tot!r}")

    # Reject recommendations from INSUFFICIENT_DATA records
    if status == "INSUFFICIENT_DATA" and tot in (
        "StrategyProfileRecommendation", "ExecutionProfileRecommendation"
    ):
        errors.append(
            f"typed_output_type {tot!r} cannot be published from an INSUFFICIENT_DATA record"
        )

    # Validate evidence IDs are unique and no future evidence
    evidence = body.get("evidence", [])
    ev_ids = [e.get("evidence_id") for e in evidence if isinstance(e, dict)]
    if len(ev_ids) != len(set(ev_ids)):
        errors.append("Duplicate evidence_id in evidence list")

    if as_of_dt is not None:
        for ev in evidence:
            if not isinstance(ev, dict):
                continue
            ev_obs = ev.get("observed_at", "")
            if not ev_obs:
                continue
            try:
                ev_ts = _parse_ts(ev_obs)
                if ev_ts.tzinfo is None:
                    errors.append(f"evidence {ev.get('evidence_id')!r}: observed_at must be timezone-aware")
                elif ev_ts > as_of_dt:
                    errors.append(
                        f"evidence {ev.get('evidence_id')!r}: observed_at ({ev_obs}) is after as_of — future evidence rejected"
                    )
            except (ValueError, TypeError):
                errors.append(f"evidence {ev.get('evidence_id')!r}: observed_at must be ISO 8601 timestamp")

    return errors


@router.post("", status_code=201)
async def create_intelligence(
    body: dict[str, Any],
    request: Request,
    _auth=Depends(require_token),
) -> dict:
    errors = _validate_record(body)
    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors})

    # Verify referenced snapshots exist and check cross-scope strategy_id
    snap_ids = body.get("input_snapshot_ids", [])
    if snap_ids:
        snap_repo = _snap_repo()
        missing = await snap_repo.verify_ids_exist(snap_ids)
        if missing:
            raise HTTPException(
                status_code=422,
                detail={"errors": [f"Unknown snapshot IDs: {missing}"]},
            )
        intel_strategy_id = (body.get("context") or {}).get("strategy_id", "")
        if intel_strategy_id:
            scope_errors = []
            for sid in snap_ids:
                snap = await snap_repo.get_by_id(sid)
                if snap and snap.get("strategy_id") and snap["strategy_id"] != intel_strategy_id:
                    scope_errors.append(
                        f"Snapshot {sid!r} strategy_id {snap['strategy_id']!r} does not match intelligence strategy_id {intel_strategy_id!r}"
                    )
            if scope_errors:
                raise HTTPException(status_code=422, detail={"errors": scope_errors})

    context = body.get("context", {})
    intel_repo = _intel_repo()

    row = {
        "intelligence_id": body["intelligence_id"],
        "producer_run_id": body.get("producer_run_id", ""),
        "skill_name": body["skill_name"],
        "skill_version": body.get("skill_version", ""),
        "model_id": body.get("model_id", "deterministic"),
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
        "input_snapshot_ids_json": json.dumps(snap_ids),
        "as_of": body["as_of"],
        "valid_until": body["valid_until"],
        "status": body["status"],
        "evidence_json": json.dumps(body.get("evidence", []), default=str),
        "findings_json": json.dumps(body.get("findings", []), default=str),
        "metrics_json": json.dumps(body.get("metrics", {}), default=str),
        "typed_output_json": json.dumps(body.get("typed_output"), default=str),
        "typed_output_type": body.get("typed_output_type", ""),
        "summary": body.get("summary", ""),
        "limitations_json": json.dumps(body.get("limitations", [])),
        "supersedes_id": body.get("supersedes_id"),
    }

    result = await intel_repo.insert(row)
    if result == "exists":
        existing = await intel_repo.get_by_id(body["intelligence_id"])
        return {"created": False, "intelligence_id": body["intelligence_id"], "record": _row_to_response(existing) if existing else None}
    return {"created": True, "intelligence_id": body["intelligence_id"]}


@router.get("")
async def list_intelligence(
    skill_name: str | None = Query(None),
    strategy_id: str | None = Query(None),
    session_date: str | None = Query(None),
    source_type: str | None = Query(None),
    typed_output_type: str | None = Query(None),
    as_of_before: str | None = Query(None),
    exclude_expired: bool = Query(True),
    exclude_fixtures: bool = Query(True),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _auth=Depends(require_token),
) -> dict:
    repo = _intel_repo()
    rows = await repo.list(
        skill_name=skill_name,
        strategy_id=strategy_id,
        session_date=session_date,
        source_type=source_type,
        typed_output_type=typed_output_type,
        as_of_before=as_of_before,
        exclude_expired=exclude_expired,
        exclude_fixtures=exclude_fixtures,
        limit=limit,
        offset=offset,
    )
    return {"items": [_row_to_response(r) for r in rows], "count": len(rows), "offset": offset, "limit": limit}


@router.get("/{intelligence_id}")
async def get_intelligence(intelligence_id: str, _auth=Depends(require_token)) -> dict:
    repo = _intel_repo()
    row = await repo.get_by_id(intelligence_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Intelligence record {intelligence_id!r} not found")
    return _row_to_response(row)
