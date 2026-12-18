"""Intelligence record publication and retrieval — DuckDB backed, canonical response."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from pydantic import ValidationError

from alt_agi.api.auth import enforce_record_access, require_token
from alt_agi.contracts.core import EvidenceEntry, IntelligenceRecord
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import (
    ENVIRONMENT_BOUND_SOURCE_TYPES,
    MARKET_WIDE_STRATEGY_ID,
    MARKET_WIDE_TYPED_OUTPUT_TYPES,
    ConflictError,
    IntelligenceRepo,
    SnapshotRepo,
    is_market_wide,
    isolation_description,
)

from alt_agi.api.auth import LEGACY_PRINCIPAL  # noqa: E402
from alt_agi.api.provenance import (  # noqa: E402
    OPERATIONAL_TYPED_OUTPUTS,
    deterministic_producers as _deterministic_producers,
    grounding_errors,
    provenance_errors,
)
from alt_agi.storage.digests import intelligence_digest  # noqa: E402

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
    "ExecutionAnalysis",
    "EventCalendar",
    "EligibilityAssessment",
    "AdvisoryAnalysis",
    "",
}


def _parse_ts(v: str) -> datetime:
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


KNOWN_AT_DESCRIPTION = (
    "Point-in-time read (ISO-8601, timezone-aware). Returns what a reader would have "
    "seen at this instant: only rows with server recorded_at <= known_at; expiry "
    "evaluated as valid_until > known_at; a record counts as superseded only if its "
    "superseder was recorded at/before known_at; a quarantine applies only if logged "
    "at/before known_at. Omitted → current state. Not the same as as_of_before "
    "(producer time)."
)


def parse_known_at(v: str | None) -> datetime | None:
    """Parse the known_at query parameter; 422 unless a timezone-aware ISO-8601 instant."""
    if v is None or v == "":
        return None
    try:
        dt = _parse_ts(v)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=422, detail="known_at must be an ISO-8601 timestamp")
    if dt.tzinfo is None:
        raise HTTPException(status_code=422, detail="known_at must be timezone-aware")
    return dt.astimezone(timezone.utc)


def _intel_repo() -> IntelligenceRepo:
    return IntelligenceRepo(get_duck())


def _snap_repo() -> SnapshotRepo:
    return SnapshotRepo(get_duck())


async def _copilot_filter(principal: Any, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop COPILOT_ANSWER records the principal may not read (GET /v1/copilot/requests rule)."""
    from alt_agi.api.copilot import filter_copilot_answers  # noqa: PLC0415

    return await filter_copilot_answers(principal, rows)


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
    known = parse_known_at(known_at)
    repo = _intel_repo()
    rows = await repo.historical_query(
        known_at=known,
        strategy_id=strategy_id,
        skill_name=skill_name,
        typed_output_type=typed_output_type,
        source_type=source_type,
        recorded_after=recorded_after,
        recorded_before=recorded_before,
        environment=environment,
        exclude_fixtures=exclude_fixtures,
        limit=limit,
    )
    rows = await _copilot_filter(_auth, rows)
    return {
        "items": rows,
        "count": len(rows),
        "known_at": known.isoformat() if known else None,
        "isolation": isolation_description(environment, exclude_fixtures),
    }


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
        MarketRegimeAssessment,
        CatalystAssessment,
        CandidateRanking,
        PortfolioContext,
        StrategyProfileRecommendation,
        ExecutionProfileRecommendation,
        ExperimentSpecification,
        ExperimentResult,
        PremktScanResult,
        PerformanceEvaluation,
        TradeSignal,
        PositionSizeRecommendation,
        ExecutionAnalysis,
    )

    _TYPED_OUTPUT_VALIDATORS.update(
        {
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
            "ExecutionAnalysis": ExecutionAnalysis,
        }
    )
    from alt_agi.contracts.core import EligibilityAssessment, EventCalendar  # noqa: PLC0415

    _TYPED_OUTPUT_VALIDATORS.update({"EventCalendar": EventCalendar, "EligibilityAssessment": EligibilityAssessment})
    from alt_agi.contracts.advisory import AdvisoryAnalysis  # noqa: PLC0415

    _TYPED_OUTPUT_VALIDATORS["AdvisoryAnalysis"] = AdvisoryAnalysis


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
        errors.append(f"typed_output must be a JSON object for typed_output_type={typed_output_type!r}")
        return

    try:
        model_cls.model_validate(typed_output)
    except Exception as exc:
        msg = str(exc)
        if len(msg) > 300:
            msg = msg[:300] + "..."
        errors.append(f"typed_output does not conform to {typed_output_type} schema: {msg}")


def _normalized_record(body: dict[str, Any]) -> dict[str, Any]:
    """Apply the API's documented defaults so the body can be validated by the
    IntelligenceRecord contract model (the same model exported to contracts/v1)."""
    ctx = body.get("context")
    ctx = dict(ctx) if isinstance(ctx, dict) else {}
    for f in (
        "installation_id",
        "environment",
        "account_ref",
        "strategy_id",
        "strategy_version",
        "config_digest",
        "data_feed",
    ):
        if ctx.get(f) is None:
            ctx[f] = ""
    return {
        **body,
        "producer_run_id": body.get("producer_run_id") or "",
        "skill_version": body.get("skill_version") or "",
        "model_id": body.get("model_id") or "deterministic",
        "context": ctx,
        "input_snapshot_ids": body.get("input_snapshot_ids") if body.get("input_snapshot_ids") is not None else [],
        "evidence": body.get("evidence") if body.get("evidence") is not None else [],
        "findings": body.get("findings") if body.get("findings") is not None else [],
        "metrics": body.get("metrics") if body.get("metrics") is not None else {},
        "summary": body.get("summary") or "",
        "limitations": body.get("limitations") if body.get("limitations") is not None else [],
    }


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
        except (ValueError, TypeError, AttributeError):
            errors.append("as_of and valid_until must be ISO 8601 timestamps")

    status = body.get("status", "")
    if status not in ("COMPLETE", "INSUFFICIENT_DATA"):
        errors.append(f"status must be COMPLETE or INSUFFICIENT_DATA, got {status!r}")

    # source_type is required and must agree with the trading environment so the
    # read-side isolation (LIVE_ACTUAL⇔live, PAPER_ACTUAL⇔paper) cannot be bypassed.
    _valid_source_types = {
        "LIVE_ACTUAL",
        "PAPER_ACTUAL",
        "HISTORICAL_REPLAY",
        "SHADOW_SIMULATION",
        "PUBLIC_OBSERVATION",
        "SYNTHETIC_FIXTURE",
        "QUARANTINED_FIXTURE",
    }
    ctx = body.get("context") if isinstance(body.get("context"), dict) else {}
    ctx_source_type = ctx.get("source_type") or ""
    ctx_env = ctx.get("environment") or ""
    if not ctx_source_type:
        errors.append("Missing required field: context.source_type")
    elif ctx_source_type not in _valid_source_types:
        errors.append(
            f"context.source_type {ctx_source_type!r} is not a valid SourceType; "
            f"must be one of {sorted(_valid_source_types)}"
        )
    else:
        errors.extend(_environment_consistency_errors(ctx_source_type, ctx_env))

    # Contract-model validation (types, nested evidence, non-finite metrics, ...)
    if not errors:
        try:
            IntelligenceRecord.model_validate(_normalized_record(body))
        except ValidationError as exc:
            for e in exc.errors():
                loc = ".".join(str(part) for part in e["loc"])
                errors.append(f"{loc}: {e['msg']}" if loc else e["msg"])

    tot = body.get("typed_output_type", "")
    if tot not in _VALID_TYPED_OUTPUT_TYPES:
        errors.append(f"Unsupported typed_output_type: {tot!r}")

    # Reject recommendations from INSUFFICIENT_DATA records
    if status == "INSUFFICIENT_DATA" and tot in ("StrategyProfileRecommendation", "ExecutionProfileRecommendation"):
        errors.append(f"typed_output_type {tot!r} cannot be published from an INSUFFICIENT_DATA record")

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
                        errors.append(
                            f"CandidateRanking.rankings[{r.get('symbol')}].contextual_rank must be a positive integer"
                        )

    # A COMPLETE record must carry its typed output — consumers act on it.
    if status == "COMPLETE" and body.get("typed_output") is None:
        errors.append("COMPLETE records require a non-null typed_output")

    # Validate typed_output against the Pydantic model for all COMPLETE records
    if status == "COMPLETE" and tot and body.get("typed_output") is not None:
        _validate_typed_output(tot, body.get("typed_output"), errors)

    return errors


def _environment_consistency_errors(source_type: str, environment: str) -> list[str]:
    """LIVE_ACTUAL must be written for environment=live, PAPER_ACTUAL for paper,
    and an account-scoped environment may not carry the other actual type."""
    errors: list[str] = []
    required_env = ENVIRONMENT_BOUND_SOURCE_TYPES.get(source_type)
    if required_env and environment != required_env:
        errors.append(
            f"context.source_type {source_type} requires context.environment={required_env!r}, got {environment!r}"
        )
    return errors


def _may_supersede(producer: str, owner: str | None, is_admin: bool, deterministic: set[str]) -> bool:
    """Supersession ownership rule.

    - A principal may supersede its own records; admin may supersede anything.
    - A DETERMINISTIC_PRODUCERS principal may also supersede records with no recorded
      owner (pre-provenance rows), the legacy shared token's records, and other
      deterministic producers' records — so the scoped ``pipeline`` token can refresh
      what the legacy token (or a previous pipeline identity) wrote on deploy day.
    - Nobody else may hide another principal's record (an agent can never supersede
      the deterministic decision of record).
    """
    if is_admin or owner == producer:
        return True
    if producer in deterministic:
        return not owner or owner == LEGACY_PRINCIPAL or owner in deterministic
    return False


@router.post("", status_code=201)
async def create_intelligence(
    body: dict[str, Any],
    request: Request,
    _auth=Depends(require_token),
) -> dict:
    errors = _validate_record(body)
    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors})

    # Market-wide public records (regime, premarket scan) are strategy-neutral: one
    # record per session shared by every strategy. Stamp the reserved strategy_id so
    # ids/supersession/idempotency do not depend on which strategy's run produced it.
    body_ctx = body.get("context") or {}
    market_wide = is_market_wide(body_ctx.get("source_type"), body.get("typed_output_type"))
    if market_wide and body_ctx.get("strategy_id") != MARKET_WIDE_STRATEGY_ID:
        body = {**body, "context": {**body_ctx, "strategy_id": MARKET_WIDE_STRATEGY_ID}}
    elif not market_wide and body_ctx.get("strategy_id") == MARKET_WIDE_STRATEGY_ID:
        # The reserved id is shared with every strategy on read; only PUBLIC_OBSERVATION
        # records of a market-wide typed output type may carry it.
        raise HTTPException(
            status_code=422,
            detail={
                "errors": [
                    f"strategy_id {MARKET_WIDE_STRATEGY_ID!r} is reserved for PUBLIC_OBSERVATION "
                    f"records of {sorted(MARKET_WIDE_TYPED_OUTPUT_TYPES)}; got "
                    f"typed_output_type={body.get('typed_output_type')!r} "
                    f"source_type={body_ctx.get('source_type')!r}"
                ]
            },
        )

    # Principals with an environments list may only write records they could read.
    enforce_record_access(
        getattr(request.state, "principal", None),
        (body.get("context") or {}).get("source_type"),
        (body.get("context") or {}).get("environment"),
    )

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
        if intel_strategy_id and not market_wide:
            scope_errors = []
            for sid in snap_ids:
                try:
                    snap = await snap_repo.get_by_id(sid)
                except Exception as exc:
                    raise HTTPException(
                        status_code=503, detail=f"Database error reading snapshot {sid!r}: {exc}"
                    ) from exc
                if snap:
                    snap_ctx = snap.get("context", {})
                    snap_strat = snap_ctx.get("strategy_id", "")
                    if snap_strat and snap_strat != intel_strategy_id:
                        scope_errors.append(
                            f"Snapshot {sid!r} strategy_id {snap_strat!r} does not match intelligence strategy_id {intel_strategy_id!r}"
                        )
            if scope_errors:
                raise HTTPException(status_code=422, detail={"errors": scope_errors})
        source_types = await snap_repo.get_source_types(snap_ids)
        quarantined = [sid for sid in snap_ids if source_types.get(sid) == "QUARANTINED_FIXTURE"]
        if quarantined:
            raise HTTPException(
                status_code=422,
                detail={"errors": [f"input_snapshot_ids cite quarantined snapshots: {quarantined}"]},
            )

    context = body.get("context", {})
    intel_repo = _intel_repo()

    # Provenance is server-assigned from the authenticated principal, never trusted
    # from the body. Only configured deterministic producers may claim "deterministic".
    principal = getattr(request.state, "principal", None)
    producer = getattr(principal, "name", None) or "unknown"
    producer_is_admin = bool(principal is not None and principal.has("admin"))
    deterministic_producers = _deterministic_producers()
    producer_is_deterministic = producer in deterministic_producers
    claimed_model = body.get("model_id", "deterministic") or "deterministic"
    if claimed_model == "deterministic" and not producer_is_deterministic:
        raise HTTPException(
            status_code=403,
            detail=(
                f"principal {producer!r} may not publish model_id='deterministic' "
                f"(reserved for: {sorted(deterministic_producers)})"
            ),
        )
    _typed = body.get("typed_output") if isinstance(body.get("typed_output"), dict) else {}
    prov_errors = await provenance_errors(
        producer=producer,
        model_id=claimed_model,
        producer_run_id=body.get("producer_run_id"),
        typed_output_type=body.get("typed_output_type", ""),
        analysis_kind=_typed.get("analysis_kind"),
    )
    if not prov_errors:
        prov_errors = await grounding_errors(
            producer=producer, producer_run_id=body.get("producer_run_id"), kind="intelligence", body=body
        )
    if prov_errors:
        raise HTTPException(status_code=422, detail={"errors": prov_errors})
    # Operational records (shared market-wide / consumed by the ORB worker) come only
    # from the deterministic producers' identity, whatever model_id they declare.
    tot = body.get("typed_output_type", "")
    if tot in OPERATIONAL_TYPED_OUTPUTS and not producer_is_deterministic:
        raise HTTPException(
            status_code=403,
            detail=(
                f"principal {producer!r} may not publish operational typed output {tot!r} "
                f"(reserved for: {sorted(deterministic_producers)})"
            ),
        )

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
        "produced_by": producer,
    }

    # Idempotent replay (same id + same content) is answered before the supersession
    # ownership rule: replaying a record that already exists changes nothing.
    stored_digest = await intel_repo.get_content_digest(body["intelligence_id"])
    if stored_digest is not None and stored_digest == intelligence_digest(row):
        existing = await intel_repo.get_by_id(body["intelligence_id"])
        return {"created": False, "intelligence_id": body["intelligence_id"], "record": existing}

    # Supersession must stay within one scope: same strategy, environment and skill.
    supersedes_id = body.get("supersedes_id")
    if supersedes_id:
        sup_errors: list[str] = []
        if supersedes_id == body["intelligence_id"]:
            sup_errors.append("supersedes_id cannot reference the record itself")
        else:
            target = await intel_repo.get_scope(supersedes_id)
            if target is None:
                sup_errors.append(f"supersedes_id {supersedes_id!r} does not exist")
            else:
                for field, mine in (
                    ("strategy_id", context.get("strategy_id", "")),
                    ("environment", context.get("environment", "")),
                    ("skill_name", body["skill_name"]),
                ):
                    if target[field] != mine:
                        sup_errors.append(
                            f"supersedes_id {supersedes_id!r} has {field}={target[field]!r}; "
                            f"a record may only supersede one with the same {field} ({mine!r})"
                        )
                owner = target.get("produced_by")
                if not _may_supersede(producer, owner, producer_is_admin, deterministic_producers):
                    sup_errors.append(
                        f"supersedes_id {supersedes_id!r} was produced by {owner!r}; "
                        f"principal {producer!r} may only supersede its own records"
                    )
        if sup_errors:
            raise HTTPException(status_code=422, detail={"errors": sup_errors})

    try:
        result = await intel_repo.insert(row)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if result == "exists":
        existing = await intel_repo.get_by_id(body["intelligence_id"])
        return {"created": False, "intelligence_id": body["intelligence_id"], "record": existing}

    # Publish SSE events — fire-and-forget, never blocks or rolls back the insert
    try:
        from alt_agi import events as _events  # noqa: PLC0415

        # Market-wide records broadcast to every strategy's subscribers (None = all).
        _strategy_id = None if market_wide else (body.get("context") or {}).get("strategy_id")
        _session_date = (body.get("context") or {}).get("session_date")
        _events.publish_nowait(
            "intelligence_published",
            {
                "intelligence_id": body["intelligence_id"],
                "skill_name": body["skill_name"],
                "typed_output_type": body.get("typed_output_type", ""),
                "status": body["status"],
                "model_id": body.get("model_id", ""),
                "summary": body.get("summary", ""),
                "session_date": _session_date,
                # For per-principal environment filtering of the SSE stream
                "source_type": (body.get("context") or {}).get("source_type", ""),
                "environment": (body.get("context") or {}).get("environment", ""),
            },
            strategy_id=_strategy_id,
        )
        # Emit a dedicated supersession event so dashboards can track Hermes lag
        if body.get("supersedes_id"):
            _events.publish_nowait(
                "intelligence_superseded",
                {
                    "intelligence_id": body["intelligence_id"],
                    "supersedes_id": body["supersedes_id"],
                    "skill_name": body["skill_name"],
                    "typed_output_type": body.get("typed_output_type", ""),
                    "model_id": body.get("model_id", ""),
                    "session_date": _session_date,
                    "source_type": (body.get("context") or {}).get("source_type", ""),
                    "environment": (body.get("context") or {}).get("environment", ""),
                },
                strategy_id=_strategy_id,
            )
    except Exception:
        pass  # event publish failure must never affect the response

    # Value measurement: an agent's advisory claims (disagreements, hypotheses, open
    # questions) become reviewable agent_findings. Never affects the write.
    if body.get("typed_output_type") == "AdvisoryAnalysis" and body.get("producer_run_id"):
        await _record_agent_findings(body, producer)

    return {"created": True, "intelligence_id": body["intelligence_id"]}


async def _record_agent_findings(body: dict[str, Any], producer: str) -> None:
    from alt_agi.api.provenance import is_agent_principal  # noqa: PLC0415
    from alt_agi.storage.agent_findings import AgentFindingsRepo  # noqa: PLC0415

    if not is_agent_principal(producer):
        return
    from alt_agi.agent_tier.evidence import claim_environments  # noqa: PLC0415
    from alt_agi.storage.agent_findings import extract_findings  # noqa: PLC0415

    ctx = body.get("context") or {}
    try:
        typed = body.get("typed_output") or {}
        # Each finding's environment comes from the evidence IT cites (a public-only defect
        # of a mixed audit stays public); the record's own scope is unchanged.
        item_envs = await claim_environments(
            extract_findings(typed),
            run_id=body["producer_run_id"],
            skill=body.get("skill_name"),
            record_environment=ctx.get("environment"),
        )
        await AgentFindingsRepo(get_duck()).record_from_advisory(
            intelligence_id=body["intelligence_id"],
            run_id=body["producer_run_id"],
            typed_output=typed,
            skill=body.get("skill_name"),
            session_date=ctx.get("session_date"),
            strategy_id=ctx.get("strategy_id"),
            environment=ctx.get("environment"),
            item_environments=item_envs,
        )
    except Exception:
        logging.getLogger(__name__).warning(
            "agent findings extraction failed for %s", body.get("intelligence_id"), exc_info=True
        )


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
    known = parse_known_at(known_at)
    repo = _intel_repo()
    rows = await repo.list(
        known_at=known,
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
    has_more = len(rows) == limit
    rows = await _copilot_filter(_auth, rows)
    return {
        "items": rows,
        "count": len(rows),
        "offset": offset,
        "limit": limit,
        "has_more": has_more,
        "known_at": known.isoformat() if known else None,
        "isolation": isolation_description(environment, exclude_fixtures),
    }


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
    import datetime as _dt  # noqa: PLC0415
    from fastapi.responses import StreamingResponse  # noqa: PLC0415

    if format not in ("jsonl", "json"):
        raise HTTPException(status_code=422, detail="format must be 'jsonl' or 'json'")

    known = parse_known_at(known_at)
    anchor = known or _dt.datetime.now(_dt.timezone.utc)
    cutoff = (anchor - _dt.timedelta(days=days)).isoformat()
    repo = _intel_repo()
    rows = await repo.historical_query(
        known_at=known,
        strategy_id=strategy_id,
        skill_name=skill_name,
        recorded_after=cutoff,
        environment=environment,
        exclude_fixtures=True,
        limit=500,
    )
    rows = await _copilot_filter(_auth, rows)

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
    repo = _intel_repo()
    row = await repo.get_by_id(intelligence_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Intelligence record {intelligence_id!r} not found")
    ctx = row.get("context") or {}
    enforce_record_access(_auth, ctx.get("source_type"), ctx.get("environment"))
    from alt_agi.api.copilot import copilot_answer_readable  # noqa: PLC0415

    if not await copilot_answer_readable(_auth, row):
        raise HTTPException(
            status_code=403,
            detail={
                "error": "COPILOT_FORBIDDEN",
                "principal": getattr(_auth, "name", None),
                "detail": "a COPILOT_ANSWER is readable only by its requester, ALT_AGI_COPILOT_PRINCIPALS or admin",
            },
        )
    return row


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
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    from alt_agi.adapters.tradingview_screener import clean_scan_rows  # noqa: PLC0415

    known = parse_known_at(known_at)
    # Session dates are US/Eastern trading days, not UTC calendar days.
    today = session_date or (known or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York")).strftime(
        "%Y-%m-%d"
    )
    repo = _intel_repo()
    # PremktScanResult is PUBLIC_OBSERVATION, so the fail-closed default isolation
    # (no environment → PUBLIC_OBSERVATION only) is exactly the right scope.
    rows = await repo.list(
        typed_output_type="PremktScanResult",
        session_date=today,
        strategy_id=strategy_id,
        environment=None,
        exclude_expired=True,
        exclude_fixtures=True,
        exclude_superseded=True,
        known_at=known,
        limit=1,
    )
    if not rows:
        return {
            "available": False,
            "session_date": today,
            "candidates": [],
            "limitations": [
                "No pre-market scan available for this session — alt-backend will use ADV-based universe fallback"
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
            "limitations": limitations
            + ["No valid candidates in stored scan — alt-backend will use ADV-based universe fallback"],
        }
    return {
        "available": True,
        "session_date": today,
        "scan_time": typed.get("scan_time"),
        "total_scanned": typed.get("total_scanned", len(candidates)),
        "candidates": candidates,
        "limitations": limitations,
    }
