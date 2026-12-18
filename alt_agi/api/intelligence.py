"""Intelligence record publication and retrieval — thin HTTP adapter over
``alt_agi.services.intelligence`` (parse → call the use case → serialize)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from alt_agi.agent_tier.advisory_findings import record_agent_findings
from alt_agi.agent_tier.evidence import check_write
from alt_agi.api.auth import require_token
from alt_agi.contracts.errors import ValidationFailed
from alt_agi.services import intelligence as intel_svc
from alt_agi.services.intelligence import (  # re-exported: back-compat for callers/tests
    VALID_TYPED_OUTPUT_TYPES as _VALID_TYPED_OUTPUT_TYPES,
    HistoryQuery,
    IntelligenceQuery,
    parse_known_at,
)
from alt_agi.storage.duckdb_database import get_generation_registry
from alt_agi.storage.duckdb_repositories import isolation_description

__all__ = ["_VALID_TYPED_OUTPUT_TYPES", "parse_known_at", "premarket_router", "router"]

router = APIRouter(prefix="/v1/intelligence", tags=["intelligence"])

KNOWN_AT_DESCRIPTION = (
    "Point-in-time read (ISO-8601, timezone-aware). Returns what a reader would have "
    "seen at this instant: only rows with server recorded_at <= known_at; expiry "
    "evaluated as valid_until > known_at; a record counts as superseded only if its "
    "superseder was recorded at/before known_at; a quarantine applies only if logged "
    "at/before known_at. Omitted → current state. Not the same as as_of_before "
    "(producer time)."
)


@router.get("/history")
async def history_query(
    strategy_id: str | None = Query(None),
    skill_name: str | None = Query(None),
    typed_output_type: str | None = Query(None),
    source_type: str | None = Query(None),
    recorded_after: str | None = Query(None),
    recorded_before: str | None = Query(None),
    environment: str | None = Query(None, description="paper | live. Omitted → PUBLIC_OBSERVATION only (fail closed)."),
    exclude_fixtures: bool = Query(
        True, description="false → also return research/fixture/quarantined records (audit)"
    ),
    known_at: str | None = Query(None, description=KNOWN_AT_DESCRIPTION),
    limit: int = Query(100, ge=1, le=500),
    _auth=Depends(require_token),
) -> dict:
    """Historical audit retrieval — ignores expiry and supersession; environment isolation applies.

    known_at: only records recorded at/before known_at, isolated by the source_type in
    force then (a quarantine logged later does not hide them).
    """
    q = HistoryQuery(
        strategy_id=strategy_id,
        skill_name=skill_name,
        typed_output_type=typed_output_type,
        source_type=source_type,
        recorded_after=recorded_after,
        recorded_before=recorded_before,
        environment=environment,
        exclude_fixtures=exclude_fixtures,
        known_at=known_at,
        limit=limit,
    )
    return await intel_svc.intelligence_history(q, _auth)


@router.get("/skill-coverage")
async def skill_coverage(
    strategy_id: str = Query(..., description="Strategy identifier, e.g. ALT-ORB-01"),
    _auth=Depends(require_token),
) -> dict:
    """DuckDB analytical: skill record counts and first/last run times for a strategy."""
    return await intel_svc.skill_coverage(strategy_id)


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
    entries = get_generation_registry()
    return {"generating": entries, "count": len(entries)}


@router.post("", status_code=201)
async def create_intelligence(
    body: dict[str, Any],
    _auth=Depends(require_token),
) -> dict:
    cmd = intel_svc.PublishIntelligence(
        body=body, principal=_auth, on_advisory=record_agent_findings, grounding=check_write
    )
    return (await intel_svc.publish_intelligence(cmd)).as_response()


@router.get("")
async def list_intelligence(
    skill_name: str | None = Query(None),
    strategy_id: str | None = Query(None),
    environment: str | None = Query(
        None,
        description="paper | live. LIVE_ACTUAL is returned only for live, PAPER_ACTUAL only for paper; "
        "PUBLIC_OBSERVATION always. Omitted → PUBLIC_OBSERVATION only (fail closed).",
    ),
    account_ref: str | None = Query(None),
    session_date: str | None = Query(None),
    source_type: str | None = Query(None),
    typed_output_type: str | None = Query(None),
    as_of_before: str | None = Query(None),
    updated_since: str | None = Query(
        None, description="ISO-8601 timestamp — return only records recorded after this time (incremental sync)"
    ),
    exclude_expired: bool = Query(True),
    exclude_fixtures: bool = Query(True, description="false → also return research/fixture records (admin/audit)"),
    exclude_superseded: bool = Query(True, description="Exclude records superseded by a newer Hermes-enhanced record"),
    known_at: str | None = Query(None, description=KNOWN_AT_DESCRIPTION),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _auth=Depends(require_token),
) -> dict:
    """Current intelligence for a scope (isolation, expiry and supersession applied).

    strategy_id also returns market-wide PUBLIC_OBSERVATION records (MarketRegimeAssessment,
    PremktScanResult; strategy_id ``__market__``) — they are shared by every strategy.

    Point-in-time: with ``known_at`` the response is exactly what this call would have
    returned at that instant (recorded_at <= known_at, valid_until > known_at, supersession
    and quarantine evaluated as of known_at). Backtests use this to replay what live
    consumers saw.
    """
    q = IntelligenceQuery(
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
        known_at=known_at,
        limit=limit,
        offset=offset,
    )
    return await intel_svc.list_intelligence(q, _auth)


@router.get("/export")
async def export_intelligence(
    strategy_id: str = Query(..., description="Strategy identifier"),
    skill_name: str | None = Query(None),
    days: int = Query(90, ge=1, le=365, description="Days of history to export"),
    format: str = Query("jsonl", description="Export format: jsonl or json"),
    environment: str | None = Query(None, description="paper | live. Omitted → PUBLIC_OBSERVATION only (fail closed)."),
    known_at: str | None = Query(None, description=KNOWN_AT_DESCRIPTION),
    _auth=Depends(require_token),
) -> Any:
    """Bulk export of intelligence records as JSONL or JSON for offline analysis.

    Returns all non-fixture records for a strategy within the requested time window.
    Use format=jsonl for streaming-friendly line-delimited JSON (one record per line).
    known_at: export the store as it stood then — records recorded at/before known_at,
    window measured back from known_at, quarantine as of known_at.

    Example:
        GET /v1/intelligence/export?strategy_id=ALT-ORB-01&days=30&format=jsonl
    """
    if format not in ("jsonl", "json"):
        raise ValidationFailed(detail="format must be 'jsonl' or 'json'")
    q = intel_svc.ExportQuery(
        strategy_id=strategy_id, skill_name=skill_name, days=days, environment=environment, known_at=known_at
    )
    rows = await intel_svc.export_rows(q, _auth)
    if format == "jsonl":

        def _gen():
            for r in rows:
                yield json.dumps(r, default=str) + "\n"

        return StreamingResponse(
            _gen(),
            media_type="application/x-ndjson",
            headers={"Content-Disposition": f'attachment; filename="intelligence-{strategy_id}-{days}d.jsonl"'},
        )
    return {
        "items": rows,
        "count": len(rows),
        "strategy_id": strategy_id,
        "days": days,
        "isolation": isolation_description(environment, True),
    }


@router.get("/{intelligence_id}")
async def get_intelligence(intelligence_id: str, _auth=Depends(require_token)) -> dict:
    return await intel_svc.get_intelligence(intelligence_id, _auth)


# ---------------------------------------------------------------------------
# Pre-market scan convenience endpoint — consumed by alt-backend
# ---------------------------------------------------------------------------

premarket_router = APIRouter(prefix="/v1/premarket-scan", tags=["premarket-scan"])


@premarket_router.get("")
async def get_premarket_scan(
    session_date: str | None = Query(None),
    strategy_id: str | None = Query(
        None,
        description="Optional. The scan is market-wide (strategy_id __market__) and is returned for any strategy_id.",
    ),
    known_at: str | None = Query(None, description=KNOWN_AT_DESCRIPTION),
    _auth=Depends(require_token),
) -> dict:
    """Return today's pre-market scan candidates as a flat list.

    Used by alt-backend to fetch the catalyst-first ORB universe.
    Returns the candidates from the latest PremktScanResult intelligence record.
    When unavailable, alt-backend falls back to its ADV-based universe.

    known_at: the scan a worker would have received at that instant (recorded_at,
    expiry, supersession and quarantine evaluated as of known_at). Without session_date,
    the session defaults to the ET date of known_at.
    """
    return await intel_svc.premarket_scan(session_date, strategy_id, known_at)
