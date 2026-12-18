"""Write-side provenance rules for non-deterministic (model/agent) producers.

1. Any intelligence/experiment write whose model_id is not "deterministic" must carry a
   non-empty ``producer_run_id`` — a model output without a run reference cannot be
   audited or reproduced.
2. Writes by an agent principal (``ALT_AGI_AGENT_PRINCIPALS``, default ``hermes``) must
   reference an alt-agi agent run that is currently active (queued/running). The MCP
   server stamps this automatically; a forged, finished or unknown run id is rejected.
3. Agent principals may only publish advisory typed outputs — never the operational
   records the ORB worker consumes (regime, catalysts, ranking, signals, sizing).
4. The operational typed outputs in ``OPERATIONAL_TYPED_OUTPUTS`` (regime, catalysts,
   ranking, premarket scan, event calendar, eligibility, trade signal, position size) may only be written by a
   ``ALT_AGI_DETERMINISTIC_PRODUCERS`` principal — whatever model_id it declares. Any
   other principal (worker, researcher, agent, even admin) gets 403: these records are
   shared with every strategy / consumed by the ORB worker, so they must come from the
   pipeline's identity. Operators correct a bad record by quarantining it.
5. Agent principals never write observations: POST /v1/snapshots and
   POST /v1/extractors/runs return 403 for them (``forbid_agent_principal``). Agent
   inputs are read from snapshots the backend / pipeline recorded.
6. Only agent principals may cite an alt-agi agent run id (``agr_…`` or the currently
   active run) as producer_run_id — another principal cannot borrow the agent's run.
7. Evidence grounding (``grounding_errors``): agent-principal writes cite evidence only
   by the server-minted ids of their run's evidence ledger (agent_tier/evidence.py).
   Unknown ids, ids from another run, claims (observations / disagreements /
   hypotheses) with empty grounded_in, evidence entries that differ from the ledger
   rendering, and reviewed_record_ids that exist in neither intelligence nor snapshots
   are rejected with 422.

The "deterministic" claim itself is restricted to DETERMINISTIC_PRODUCERS in
api/intelligence.py.
"""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from alt_agi.config import settings

# Typed outputs an agent principal may publish. Everything else (MarketRegimeAssessment,
# CatalystAssessment, CandidateRanking, PremktScanResult, TradeSignal,
# PositionSizeRecommendation, ...) is operational and deterministic-only for agents.
ADVISORY_TYPED_OUTPUTS = frozenset({
    "AdvisoryAnalysis",
    "ExecutionAnalysis",        # model added by the contracts track (Track A)
    "PerformanceEvaluation",
    "ExperimentSpecification",
    "ExperimentResult",
})


# Operational records: shared market-wide or consumed by the ORB worker. Writable only
# by DETERMINISTIC_PRODUCERS principals (rule 4).
OPERATIONAL_TYPED_OUTPUTS = frozenset({
    "MarketRegimeAssessment",
    "CatalystAssessment",
    "CandidateRanking",
    "PremktScanResult",
    "EventCalendar",
    "EligibilityAssessment",
    # Nothing produces these today; reserving them stops any other writer from
    # publishing sizing / signal-like records the order path might come to trust.
    "TradeSignal",
    "PositionSizeRecommendation",
})

AGENT_RUN_ID_PREFIX = "agr_"


def deterministic_producers() -> set[str]:
    return {p.strip() for p in settings.DETERMINISTIC_PRODUCERS.split(",") if p.strip()}


def is_deterministic_producer(name: str | None) -> bool:
    return bool(name) and name in deterministic_producers()


def agent_principals() -> set[str]:
    return {p.strip() for p in settings.AGENT_PRINCIPALS.split(",") if p.strip()}


def is_agent_principal(name: str | None) -> bool:
    return bool(name) and name in agent_principals()


def forbid_agent_principal(principal: Any, what: str) -> None:
    """403 when an agent principal attempts an observation write (rule 5)."""
    name = getattr(principal, "name", None)
    if is_agent_principal(name):
        raise HTTPException(status_code=403, detail={
            "error": "AGENT_WRITE_FORBIDDEN", "principal": name,
            "detail": f"agent principals may not write {what}; agents publish advisory "
                      "intelligence only (via the MCP tools) and read observations recorded "
                      "by the backend/pipeline",
        })


def read_only_run_error(run_ref: str | None, *, typed_output_type: str | None = None,
                        analysis_kind: str | None = None) -> str | None:
    """A read-only agent run (operator-copilot) may write exactly one thing: its
    AdvisoryAnalysis COPILOT_ANSWER. Any other write citing it is refused server-side
    (not left to the prompt or to verification after the record exists)."""
    from alt_agi.agent_tier.service import OPERATOR_COPILOT_SKILL, current_run  # noqa: PLC0415
    run = current_run()
    ref = (run_ref or "").strip()
    if run is None or not ref or run.run_id != ref or run.skill != OPERATOR_COPILOT_SKILL:
        return None
    if typed_output_type == "AdvisoryAnalysis" and analysis_kind == "COPILOT_ANSWER":
        return None
    return (f"run {ref!r} is a read-only operator-copilot run: it may only publish its "
            "AdvisoryAnalysis COPILOT_ANSWER")


async def provenance_errors(
    *,
    producer: str | None,
    model_id: str | None,
    producer_run_id: str | None,
    typed_output_type: str | None = None,
    analysis_kind: str | None = None,
) -> list[str]:
    errors: list[str] = []
    model = model_id or "deterministic"
    run_ref = (producer_run_id or "").strip()
    agent = is_agent_principal(producer)

    if (model != "deterministic" or agent) and not run_ref:
        errors.append(
            "producer_run_id is required for non-deterministic producers "
            f"(model_id={model!r}, principal={producer!r})"
        )
    if run_ref and not agent and _cites_agent_run(run_ref):
        errors.append(
            f"producer_run_id {run_ref!r} is an alt-agi agent run; only agent principals "
            f"{sorted(agent_principals())} may cite it (principal={producer!r})"
        )
    if agent:
        if typed_output_type is not None and typed_output_type not in ADVISORY_TYPED_OUTPUTS:
            errors.append(
                f"agent principal {producer!r} may only publish advisory typed outputs "
                f"{sorted(ADVISORY_TYPED_OUTPUTS)}; got {typed_output_type!r}"
            )
        if run_ref and not await _run_is_active(run_ref):
            errors.append(
                f"producer_run_id {run_ref!r} is not an active alt-agi agent run"
            )
    ro = read_only_run_error(run_ref, typed_output_type=typed_output_type,
                             analysis_kind=analysis_kind)
    if ro:
        errors.append(ro)
    return errors


async def grounding_errors(*, producer: str | None, producer_run_id: str | None,
                           kind: str, body: dict[str, Any]) -> list[str]:
    """Rule 7 — only for agent principals with a run reference (rule 2 covers the rest)."""
    run_ref = (producer_run_id or "").strip()
    if not is_agent_principal(producer) or not run_ref:
        return []
    from alt_agi.agent_tier.evidence import check_write  # noqa: PLC0415
    return await check_write(kind, body, run_ref)


def _cites_agent_run(run_ref: str) -> bool:
    """True when run_ref is an agent run id (minted ``agr_…``) or the active run."""
    if run_ref.startswith(AGENT_RUN_ID_PREFIX):
        return True
    try:
        from alt_agi.agent_tier.service import current_run  # noqa: PLC0415
        active = current_run()
    except Exception:
        return False
    return active is not None and active.run_id == run_ref


async def _run_is_active(run_id: str) -> bool:
    from alt_agi.storage.agent_runs import AgentRunRepo  # noqa: PLC0415
    from alt_agi.storage.duckdb_database import get_duck  # noqa: PLC0415
    try:
        return await AgentRunRepo(get_duck()).is_active(run_id)
    except Exception:
        return False


def body_model_id(body: dict[str, Any]) -> str:
    return body.get("model_id") or "deterministic"


# ── CANDIDATES snapshot producers (defense in depth for the ranking pipeline) ──

def _csv(raw: str | None) -> set[str]:
    return {p.strip() for p in (raw or "").split(",") if p.strip()}


def pipeline_principal_name() -> str:
    """Name of the principal the in-process pipeline authenticates as ("pipeline" when no
    token is configured/resolvable). In-process imports stamp snapshots with it."""
    from alt_agi.api.auth import TokenConfigError, authenticate  # noqa: PLC0415
    token = settings.pipeline_token
    try:
        principal = authenticate(token) if token else None
    except TokenConfigError:
        principal = None
    return principal.name if principal is not None else "pipeline"


def candidate_snapshot_producers() -> set[str]:
    """Principals whose CANDIDATES snapshots the pipeline may rank: CANDIDATE_SNAPSHOT_PRODUCERS
    + the pipeline principal + configured admin principals — never a role or agent principal."""
    from alt_agi.api.auth import TokenConfigError, configured_tokens, role_principal_names  # noqa: PLC0415
    names = _csv(settings.CANDIDATE_SNAPSHOT_PRODUCERS) | {pipeline_principal_name()}
    try:
        names |= {e.name for e in configured_tokens() if "admin" in e.scopes}
    except TokenConfigError:
        pass
    return names - set(role_principal_names()) - agent_principals()


def candidate_snapshot_trusted(snapshot: dict[str, Any], *, producers: set[str],
                               legacy_cutoff: str | None) -> bool:
    """True when the pipeline may rank this CANDIDATES snapshot.

    ``produced_by`` must be one of ``producers``; a NULL ``produced_by`` (row written
    before migration 17) is accepted only when it was recorded before ``legacy_cutoff``
    (the ISO instant the column appeared)."""
    from datetime import datetime  # noqa: PLC0415
    produced_by = snapshot.get("produced_by")
    if produced_by:
        return produced_by in producers
    if not legacy_cutoff:
        return False
    try:
        recorded = snapshot.get("recorded_at")
        recorded_dt = recorded if isinstance(recorded, datetime) else datetime.fromisoformat(
            str(recorded).replace("Z", "+00:00"))
        return recorded_dt < datetime.fromisoformat(legacy_cutoff)
    except (TypeError, ValueError):
        return False
