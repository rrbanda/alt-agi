"""Intelligence record publication and retrieval."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from alt_agi.api.auth import require_token
from alt_agi.storage.database import get_db
from alt_agi.storage.repositories import IntelligenceRepo, SnapshotRepo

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

    as_of = body.get("as_of", "")
    valid_until = body.get("valid_until", "")
    if as_of and valid_until:
        try:
            ao = datetime.fromisoformat(as_of)
            vu = datetime.fromisoformat(valid_until)
            if ao.tzinfo is None or vu.tzinfo is None:
                errors.append("as_of and valid_until must be timezone-aware")
            elif vu <= ao:
                errors.append("valid_until must be after as_of")
        except ValueError:
            errors.append("as_of and valid_until must be ISO 8601 timestamps")

    status = body.get("status", "")
    if status not in ("COMPLETE", "INSUFFICIENT_DATA"):
        errors.append(f"status must be COMPLETE or INSUFFICIENT_DATA, got {status!r}")

    if status == "COMPLETE" and body.get("typed_output_type") in (
        "StrategyProfileRecommendation", "ExecutionProfileRecommendation"
    ):
        pass  # recommendations allowed from COMPLETE records

    tot = body.get("typed_output_type", "")
    if tot not in _VALID_TYPED_OUTPUT_TYPES:
        errors.append(f"Unsupported typed_output_type: {tot!r}")

    # Validate evidence IDs are unique
    evidence = body.get("evidence", [])
    ev_ids = [e.get("evidence_id") for e in evidence if isinstance(e, dict)]
    if len(ev_ids) != len(set(ev_ids)):
        errors.append("Duplicate evidence_id in evidence list")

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

    # Verify referenced snapshots exist
    snap_ids = body.get("input_snapshot_ids", [])
    if snap_ids:
        snap_repo = _snap_repo()
        missing = await snap_repo.verify_ids_exist(snap_ids)
        if missing:
            raise HTTPException(
                status_code=422,
                detail={"errors": [f"Unknown snapshot IDs: {missing}"]},
            )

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
        return {"created": False, "intelligence_id": body["intelligence_id"], "record": existing}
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
    return {"items": rows, "count": len(rows), "offset": offset, "limit": limit}


@router.get("/{intelligence_id}")
async def get_intelligence(intelligence_id: str, _auth=Depends(require_token)) -> dict:
    repo = _intel_repo()
    row = await repo.get_by_id(intelligence_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Intelligence record {intelligence_id!r} not found")
    return row
