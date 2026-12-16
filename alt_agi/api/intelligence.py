"""Intelligence record publication and retrieval — DuckDB backed, canonical response."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from pydantic import ValidationError

from alt_agi.api.auth import require_token
from alt_agi.contracts.core import EvidenceEntry
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import IntelligenceRepo, SnapshotRepo, ConflictError

router = APIRouter(prefix="/v1/intelligence", tags=["intelligence"])

_VALID_TYPED_OUTPUT_TYPES = {
    "MarketRegimeAssessment",
    "CatalystAssessment",
    "CandidateRanking",
    "PortfolioContext",
    "StrategyProfileRecommendation",
    "ExecutionProfileRecommendation",
    "ExperimentSpecification",
    "ExperimentResult",
    "PerformanceEvaluation",
    "PremktScanResult",
    "TradeSignal",
    "PositionSizeRecommendation",
    "",
}


def _parse_ts(v: str) -> datetime:
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


def _intel_repo() -> IntelligenceRepo:
    return IntelligenceRepo(get_duck())


def _snap_repo() -> SnapshotRepo:
    return SnapshotRepo(get_duck())


@router.get("/history")
async def history_query(
    strategy_id: str | None = Query(None),
    skill_name: str | None = Query(None),
    typed_output_type: str | None = Query(None),
    source_type: str | None = Query(None),
    recorded_after: str | None = Query(None),
    recorded_before: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    _auth=Depends(require_token),
) -> dict:
    """Historical audit retrieval — all records regardless of expiry or source_type."""
    repo = _intel_repo()
    rows = await repo.historical_query(
        strategy_id=strategy_id,
        skill_name=skill_name,
        typed_output_type=typed_output_type,
        source_type=source_type,
        recorded_after=recorded_after,
        recorded_before=recorded_before,
        limit=limit,
    )
    return {"items": rows, "count": len(rows)}


@router.get("/skill-coverage")
async def skill_coverage(
    strategy_id: str = Query(..., description="Strategy identifier, e.g. ALT-ORB-01"),
    _auth=Depends(require_token),
) -> dict:
    """DuckDB analytical: skill record counts and first/last run times for a strategy."""
    repo = _intel_repo()
    return await repo.skill_coverage(strategy_id=strategy_id)


@router.get("/generating")
async def generating_records(_auth=Depends(require_token)) -> dict:
    """Active intelligence generation entries — records currently being produced.

    Returns entries from the in-memory generation registry (TTL=120s).
    An empty list means no intelligence is currently being generated.

    Use this to distinguish 'being generated' from 'never ran' when checking
    whether a CandidateRanking is available for a session.

    Example:
        GET /v1/intelligence/generating
        → {"generating":[{"strategy_id":"ALT-ORB-01","session_date":"2026-11-28",
                           "typed_output_type":"CandidateRanking",
                           "producer":"pipeline-runner-01",
                           "started_at":"2026-11-28T09:35:32+00:00"}],"count":1}
    """
    from alt_agi.storage.duckdb_database import get_generation_registry
    entries = get_generation_registry()
    return {"generating": entries, "count": len(entries)}


_TYPED_OUTPUT_VALIDATORS: dict[str, type] = {}


def _build_validators() -> None:
    """Lazily populate typed_output validator map from contracts.core Pydantic models."""
    from alt_agi.contracts.core import (
        MarketRegimeAssessment, CatalystAssessment, CandidateRanking,
        PortfolioContext, StrategyProfileRecommendation,
        ExecutionProfileRecommendation, ExperimentSpecification,
        ExperimentResult, PremktScanResult, PerformanceEvaluation,
        TradeSignal, PositionSizeRecommendation,
    )
    _TYPED_OUTPUT_VALIDATORS.update({
        "MarketRegimeAssessment": MarketRegimeAssessment,
        "CatalystAssessment": CatalystAssessment,
        "CandidateRanking": CandidateRanking,
        "PortfolioContext": PortfolioContext,
        "StrategyProfileRecommendation": StrategyProfileRecommendation,
        "ExecutionProfileRecommendation": ExecutionProfileRecommendation,
        "ExperimentSpecification": ExperimentSpecification,
        "ExperimentResult": ExperimentResult,
        "PremktScanResult": PremktScanResult,
        "PerformanceEvaluation": PerformanceEvaluation,
        "TradeSignal": TradeSignal,
        "PositionSizeRecommendation": PositionSizeRecommendation,
    })


def _validate_typed_output(typed_output_type: str, typed_output: Any, errors: list[str]) -> None:
    """Validate typed_output against the declared Pydantic model (COMPLETE records only).

    Uses contracts/core.py models — the same schemas exported to contracts/v1/*.json.
    Pydantic v2 model_validate handles string→datetime coercion automatically.
    """
    if not _TYPED_OUTPUT_VALIDATORS:
        _build_validators()

    model_cls = _TYPED_OUTPUT_VALIDATORS.get(typed_output_type)
    if model_cls is None:
        return  # unknown or empty type — outer validation already flagged it

    if not isinstance(typed_output, dict):
        errors.append(
            f"typed_output must be a JSON object for typed_output_type={typed_output_type!r}"
        )
        return

    try:
        model_cls.model_validate(typed_output)
    except Exception as exc:
        msg = str(exc)
        if len(msg) > 300:
            msg = msg[:300] + "..."
        errors.append(
            f"typed_output does not conform to {typed_output_type} schema: {msg}"
        )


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

    # Validate source_type at write time so isolation invariants are enforced on ingress
    _valid_source_types = {
        "LIVE_ACTUAL", "PAPER_ACTUAL", "HISTORICAL_REPLAY",
        "SHADOW_SIMULATION", "PUBLIC_OBSERVATION",
        "SYNTHETIC_FIXTURE", "QUARANTINED_FIXTURE",
    }
    ctx_source_type = body.get("context", {}).get("source_type", "")
    if ctx_source_type and ctx_source_type not in _valid_source_types:
        errors.append(
            f"context.source_type {ctx_source_type!r} is not a valid SourceType; "
            f"must be one of {sorted(_valid_source_types)}"
        )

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

    # Validate evidence entries against EvidenceEntry schema (required fields, timestamp format)
    for ev in evidence:
        if not isinstance(ev, dict):
            errors.append("evidence list contains a non-dict entry")
            continue
        try:
            EvidenceEntry.model_validate(ev)
        except ValidationError as exc:
            eid = ev.get("evidence_id", "<unknown>")
            for e in exc.errors():
                errors.append(f"evidence {eid!r}: {'.'.join(str(l) for l in e['loc'])}: {e['msg']}")

    # Enforce typed output contracts for specific types
    if status == "COMPLETE" and tot == "CandidateRanking":
        typed_out = body.get("typed_output")
        if not isinstance(typed_out, dict):
            errors.append("COMPLETE CandidateRanking requires a valid typed_output dict")
        else:
            if not typed_out.get("candidate_snapshot_id"):
                errors.append("CandidateRanking.candidate_snapshot_id required")
            if typed_out.get("completeness") not in ("COMPLETE", "PARTIAL", "INSUFFICIENT"):
                errors.append("CandidateRanking.completeness must be COMPLETE, PARTIAL, or INSUFFICIENT")
            rankings = typed_out.get("rankings", [])
            if not isinstance(rankings, list):
                errors.append("CandidateRanking.rankings must be a list")
            else:
                symbols = [r.get("symbol") for r in rankings if isinstance(r, dict)]
                if len(symbols) != len(set(symbols)):
                    errors.append("CandidateRanking.rankings contains duplicate symbols")
                for r in rankings:
                    if not isinstance(r, dict):
                        continue
                    cr = r.get("contextual_rank")
                    if cr is not None and (not isinstance(cr, int) or cr < 1):
                        errors.append(f"CandidateRanking.rankings[{r.get('symbol')}].contextual_rank must be a positive integer")

    # Validate typed_output against the Pydantic model for all COMPLETE records
    if status == "COMPLETE" and tot and tot != "" and body.get("typed_output") is not None:
        _validate_typed_output(tot, body.get("typed_output"), errors)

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
                try:
                    snap = await snap_repo.get_by_id(sid)
                except Exception as exc:
                    raise HTTPException(status_code=503, detail=f"Database error reading snapshot {sid!r}: {exc}") from exc
                if snap:
                    snap_ctx = snap.get("context", {})
                    snap_strat = snap_ctx.get("strategy_id", "")
                    if snap_strat and snap_strat != intel_strategy_id:
                        scope_errors.append(
                            f"Snapshot {sid!r} strategy_id {snap_strat!r} does not match intelligence strategy_id {intel_strategy_id!r}"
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
        "input_snapshot_ids": snap_ids,
        "as_of": body["as_of"],
        "valid_until": body["valid_until"],
        "status": body["status"],
        "evidence": body.get("evidence", []),
        "findings": body.get("findings", []),
        "metrics": body.get("metrics", {}),
        "typed_output": body.get("typed_output"),
        "typed_output_type": body.get("typed_output_type", ""),
        "summary": body.get("summary", ""),
        "limitations": body.get("limitations", []),
        "supersedes_id": body.get("supersedes_id"),
    }

    try:
        result = await intel_repo.insert(row)
    except ConflictError:
        raise HTTPException(status_code=409, detail=f"Intelligence record {body['intelligence_id']!r} exists with different producer_run_id")

    if result == "exists":
        existing = await intel_repo.get_by_id(body["intelligence_id"])
        return {"created": False, "intelligence_id": body["intelligence_id"], "record": existing}

    # Publish SSE events — fire-and-forget, never blocks or rolls back the insert
    try:
        import asyncio as _asyncio  # noqa: PLC0415
        from alt_agi import events as _events  # noqa: PLC0415
        _strategy_id = (body.get("context") or {}).get("strategy_id")
        _session_date = (body.get("context") or {}).get("session_date")
        _asyncio.create_task(_events.publish(
            "intelligence_published",
            {
                "intelligence_id": body["intelligence_id"],
                "skill_name": body["skill_name"],
                "typed_output_type": body.get("typed_output_type", ""),
                "status": body["status"],
                "model_id": body.get("model_id", ""),
                "summary": body.get("summary", ""),
                "session_date": _session_date,
            },
            strategy_id=_strategy_id,
        ))
        # Emit a dedicated supersession event so dashboards can track Hermes lag
        if body.get("supersedes_id"):
            _asyncio.create_task(_events.publish(
                "intelligence_superseded",
                {
                    "intelligence_id": body["intelligence_id"],
                    "supersedes_id": body["supersedes_id"],
                    "skill_name": body["skill_name"],
                    "typed_output_type": body.get("typed_output_type", ""),
                    "model_id": body.get("model_id", ""),
                    "session_date": _session_date,
                },
                strategy_id=_strategy_id,
            ))
    except Exception:
        pass  # event publish failure must never affect the response

    return {"created": True, "intelligence_id": body["intelligence_id"]}


@router.get("")
async def list_intelligence(
    skill_name: str | None = Query(None),
    strategy_id: str | None = Query(None),
    environment: str | None = Query(None),
    account_ref: str | None = Query(None),
    session_date: str | None = Query(None),
    source_type: str | None = Query(None),
    typed_output_type: str | None = Query(None),
    as_of_before: str | None = Query(None),
    updated_since: str | None = Query(None, description="ISO-8601 timestamp — return only records recorded after this time (incremental sync)"),
    exclude_expired: bool = Query(True),
    exclude_fixtures: bool = Query(True),
    exclude_superseded: bool = Query(True, description="Exclude records superseded by a newer Hermes-enhanced record"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _auth=Depends(require_token),
) -> dict:
    repo = _intel_repo()
    rows = await repo.list(
        skill_name=skill_name,
        strategy_id=strategy_id,
        environment=environment,
        account_ref=account_ref,
        session_date=session_date,
        source_type=source_type,
        typed_output_type=typed_output_type,
        as_of_before=as_of_before,
        updated_since=updated_since,
        exclude_expired=exclude_expired,
        exclude_fixtures=exclude_fixtures,
        exclude_superseded=exclude_superseded,
        limit=limit,
        offset=offset,
    )
    return {
        "items": rows,
        "count": len(rows),
        "offset": offset,
        "limit": limit,
        "has_more": len(rows) == limit,
    }


@router.get("/export")
async def export_intelligence(
    strategy_id: str = Query(..., description="Strategy identifier"),
    skill_name: str | None = Query(None),
    days: int = Query(90, ge=1, le=365, description="Days of history to export"),
    format: str = Query("jsonl", description="Export format: jsonl or json"),
    _auth=Depends(require_token),
) -> Any:
    """Bulk export of intelligence records as JSONL or JSON for offline analysis.

    Returns all non-fixture records for a strategy within the requested time window.
    Use format=jsonl for streaming-friendly line-delimited JSON (one record per line).

    Example:
        GET /v1/intelligence/export?strategy_id=ALT-ORB-01&days=30&format=jsonl
    """
    import datetime as _dt  # noqa: PLC0415
    from fastapi.responses import StreamingResponse  # noqa: PLC0415

    if format not in ("jsonl", "json"):
        raise HTTPException(status_code=422, detail="format must be 'jsonl' or 'json'")

    cutoff = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=days)).isoformat()
    repo = _intel_repo()
    rows = await repo.historical_query(
        strategy_id=strategy_id,
        skill_name=skill_name,
        recorded_after=cutoff,
        limit=500,
    )
    # Filter fixtures
    rows = [r for r in rows if r.get("context", {}).get("source_type") not in
            ("SYNTHETIC_FIXTURE", "QUARANTINED_FIXTURE")]

    if format == "jsonl":
        def _gen():
            for r in rows:
                yield json.dumps(r, default=str) + "\n"
        return StreamingResponse(
            _gen(),
            media_type="application/x-ndjson",
            headers={"Content-Disposition": f'attachment; filename="intelligence-{strategy_id}-{days}d.jsonl"'},
        )
    return {"items": rows, "count": len(rows), "strategy_id": strategy_id, "days": days}


@router.get("/{intelligence_id}")
async def get_intelligence(intelligence_id: str, _auth=Depends(require_token)) -> dict:
    repo = _intel_repo()
    row = await repo.get_by_id(intelligence_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Intelligence record {intelligence_id!r} not found")
    return row


# ---------------------------------------------------------------------------
# Pre-market scan convenience endpoint — consumed by alt-backend
# ---------------------------------------------------------------------------

premarket_router = APIRouter(prefix="/v1/premarket-scan", tags=["premarket-scan"])


@premarket_router.get("")
async def get_premarket_scan(
    session_date: str | None = Query(None),
    _auth=Depends(require_token),
) -> dict:
    """Return today's pre-market scan candidates as a flat list.

    Used by alt-backend to fetch the catalyst-first ORB universe.
    Returns the candidates from the latest PremktScanResult intelligence record.
    When unavailable, alt-backend falls back to its ADV-based universe.
    """
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    from alt_agi.adapters.tradingview_screener import clean_scan_rows  # noqa: PLC0415

    # Session dates are US/Eastern trading days, not UTC calendar days.
    today = session_date or datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    repo = _intel_repo()
    rows = await repo.list(
        typed_output_type="PremktScanResult",
        session_date=today,
        exclude_expired=True,
        exclude_fixtures=True,
        exclude_superseded=True,
        limit=1,
    )
    if not rows:
        return {
            "available": False,
            "session_date": today,
            "candidates": [],
            "limitations": [
                "No pre-market scan available for this session — "
                "alt-backend will use ADV-based universe fallback"
            ],
        }
    record = rows[0]
    typed = record.get("typed_output") or {}
    candidates = typed.get("candidates", [])
    # Read-time row cleaning: drop only rows that cannot be valid candidates
    # (price under the scan's own floor, missing gap) so a record written while
    # upstream filters were broken never reaches the worker as junk.
    min_price = float((record.get("metrics") or {}).get("min_price") or 5.0)
    candidates, dropped = clean_scan_rows(candidates, min_price=min_price)
    limitations = list(record.get("limitations", []))
    if any(dropped.values()):
        limitations.append(f"SCAN_ROWS_DROPPED_AT_READ: {dropped}")
    if not candidates:
        return {
            "available": False,
            "session_date": today,
            "candidates": [],
            "limitations": limitations + [
                "No valid candidates in stored scan — alt-backend will use ADV-based universe fallback"
            ],
        }
    return {
        "available": True,
        "session_date": today,
        "scan_time": typed.get("scan_time"),
        "total_scanned": typed.get("total_scanned", len(candidates)),
        "candidates": candidates,
        "limitations": limitations,
    }
