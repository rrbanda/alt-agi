"""Agent-tier run ledger and on-demand trigger.

GET  /v1/agent/status        (read)  — is the (mandatory) agent tier configured and its gateway up?
GET  /v1/agent/runs          (read)  — recent runs with status / verification
GET  /v1/agent/runs/{run_id} (read)
POST /v1/agent/runs          (admin) — run one named agent skill now with JSON args.
     Admin, not write: it spends LLM budget and drives an agent that holds a write
     token, and the agent's own (write) principal must not be able to spawn runs.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from alt_agi.contracts.errors import Conflict, NotFound, ServiceUnavailable, ValidationFailed
from alt_agi.agent_tier import service
from alt_agi.api.auth import Principal, enforce_environment, require_token
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck

EVAL_TRIGGER = "eval"
router = APIRouter(prefix="/v1/agent", tags=["agent"])


class AgentRunRequest(BaseModel):
    skill: str = Field(description="Agent skill name (skills/<name>/SKILL.md)")
    args: dict[str, Any] = Field(default_factory=dict, description="Skill arguments (JSON data)")
    session_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


@router.get("/status")
async def agent_status(
    refresh: bool = Query(False, description="Probe the gateway now instead of using the cached result"),
    _auth=Depends(require_token),
) -> dict:
    """Agent-tier liveness: configuration, gateway reachability (cached probe of
    GET {AGENT_URL}/v1/models), the active run. alt-agi's own liveness never depends on it."""
    from alt_agi.agent_tier import gateway  # noqa: PLC0415
    from alt_agi.config import settings  # noqa: PLC0415
    from alt_agi.services.provenance import agent_principals  # noqa: PLC0415

    gw = await gateway.probe(force=refresh)
    active = service.current_run()
    return {
        "required": settings.agent_required,
        "configured": bool(settings.AGENT_URL and settings.AGENT_API_KEY.get_secret_value()),
        "mcp_enabled": settings.mcp_enabled,
        "agent_principals": sorted(agent_principals()),
        "gateway": gw,
        "active_run": ({"run_id": active.run_id, "skill": active.skill} if active else None),
        "chat_run": ({"run_id": chat.run_id, "skill": chat.skill} if (chat := service.state().chat) else None),
        "office_run": ({"run_id": off.run_id, "skill": off.skill} if (off := service.state().office) else None),
        "advisory_only": True,
        **(await service.status_extras()),
    }


def principal_environments(principal: Any) -> frozenset[str] | None:
    """The caller's allowed account environments (None = unrestricted)."""
    return principal.environments if isinstance(principal, Principal) else None


def run_environment(row: dict[str, Any]) -> str:
    from alt_agi.config import settings  # noqa: PLC0415

    args = args_raw if isinstance(args_raw := row.get("args"), dict) else {}
    return str(args.get("environment") or settings.AGENT_SCHEDULE_ENVIRONMENT or "paper")


@router.get("/runs")
async def list_agent_runs(
    skill: str | None = Query(None),
    status: str | None = Query(None),
    session_date: str | None = Query(None),
    environment: str | None = Query(None, description="paper | live — the run's account environment"),
    limit: int = Query(50, ge=1, le=200),
    _auth=Depends(require_token),
) -> dict:
    """Runs visible to the caller: a token with an ``environments`` list sees only runs
    whose account environment is in it (ENVIRONMENT_FORBIDDEN for other environment=)."""
    items = await AgentRunRepo(get_duck()).list(
        skill=skill,
        status=status,
        session_date=session_date,
        limit=limit,
        environments=principal_environments(_auth),
        environment=environment,
    )
    from alt_agi.services.copilot_requests import redact_run  # noqa: PLC0415

    items = [redact_run(r, _auth) for r in items]
    active = service.current_run()
    return {
        "items": items,
        "count": len(items),
        "active_run_id": active.run_id if active else None,
        "allowed_skills": sorted(service.AGENT_SKILLS),
    }


@router.get("/runs/{run_id}")
async def get_agent_run(run_id: str, _auth=Depends(require_token)) -> dict:
    row = await AgentRunRepo(get_duck()).get(run_id)
    if row is None:
        raise NotFound(detail=f"agent run {run_id!r} not found")
    enforce_environment(_auth, run_environment(row))
    from alt_agi.services.copilot_requests import redact_run  # noqa: PLC0415

    return redact_run(row, _auth)


@router.post("/runs", status_code=202)
async def trigger_agent_run(body: AgentRunRequest, principal=Depends(require_token)) -> dict:
    args = dict(body.args)
    if args.get("environment"):
        enforce_environment(principal, str(args["environment"]))
    if body.session_date:
        args.setdefault("session_date", body.session_date)
    # Evaluation replay (args.eval=true): the run's records are SHADOW_SIMULATION — invisible
    # to operational reads, no findings, excluded from the value report; GET /v1/agent/evals.
    is_eval = bool(args.get("eval"))
    if is_eval:
        args["eval"] = True
        args["label"] = str(args.get("label") or "eval")[:100]
    try:
        run_id = await service.start_run(
            body.skill,
            args,
            trigger=EVAL_TRIGGER if is_eval else "on_demand",
            requested_by=getattr(principal, "name", "unknown"),
            session_date=body.session_date or args.get("session_date"),
        )
    except service.AgentTierDisabled as exc:
        raise ServiceUnavailable(detail=str(exc)) from None
    except service.UnknownSkill as exc:
        raise ValidationFailed(detail=str(exc)) from None
    except service.InvalidRunArgs as exc:
        raise ValidationFailed(detail=str(exc)) from None
    except (service.AgentBusy, service.AgentGatewayBusy) as exc:
        raise Conflict(detail=str(exc)) from None
    return {"run_id": run_id, "status": "queued", "message": "Agent run started — poll GET /v1/agent/runs/{run_id}"}
