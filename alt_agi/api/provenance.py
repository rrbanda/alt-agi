"""Write-side provenance rules for non-deterministic (model/agent) producers.

1. Any intelligence/experiment write whose model_id is not "deterministic" must carry a
   non-empty ``producer_run_id`` — a model output without a run reference cannot be
   audited or reproduced.
2. Writes by an agent principal (``ALT_AGI_AGENT_PRINCIPALS``, default ``hermes``) must
   reference an alt-agi agent run that is currently active (queued/running). The MCP
   server stamps this automatically; a forged, finished or unknown run id is rejected.
3. Agent principals may only publish advisory typed outputs — never the operational
   records the ORB worker consumes (regime, catalysts, ranking, signals, sizing).

The "deterministic" claim itself is restricted to DETERMINISTIC_PRODUCERS in
api/intelligence.py.
"""
from __future__ import annotations

from typing import Any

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


def agent_principals() -> set[str]:
    return {p.strip() for p in settings.AGENT_PRINCIPALS.split(",") if p.strip()}


def is_agent_principal(name: str | None) -> bool:
    return bool(name) and name in agent_principals()


async def provenance_errors(
    *,
    producer: str | None,
    model_id: str | None,
    producer_run_id: str | None,
    typed_output_type: str | None = None,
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
    return errors


async def _run_is_active(run_id: str) -> bool:
    from alt_agi.storage.agent_runs import AgentRunRepo  # noqa: PLC0415
    from alt_agi.storage.duckdb_database import get_duck  # noqa: PLC0415
    try:
        return await AgentRunRepo(get_duck()).is_active(run_id)
    except Exception:
        return False


def body_model_id(body: dict[str, Any]) -> str:
    return body.get("model_id") or "deterministic"
