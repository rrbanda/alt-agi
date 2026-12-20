"""Strategy Copilot — on-demand natural-language strategy questions / ideas.

POST /v1/copilot/requests       (write + COPILOT_PRINCIPALS or admin) — {"text"} → 202
     {request_id, run_id, status}: starts a ``strategy-copilot`` agent run through the normal
     harness (agent_tier/service.start_run, trigger ``copilot``) with the text as labelled,
     untrusted data in the run args.
GET  /v1/copilot/requests/{id}  (read + the requester, COPILOT_PRINCIPALS or admin) — status and,
     once the run is verified, the CopilotAnswer with links to each experiment's proof card.

Who may ask (``services.copilot.require_copilot_principal``): a write-capable human / UI identity — a name in
``COPILOT_PRINCIPALS`` (default ``alt-ui``) or an admin-scoped principal. Agent principals
(hermes: the agent must not spawn its own runs), deterministic producers (the pipeline
identity) → 403 ``COPILOT_FORBIDDEN``; role principals (runner / promoter / issue filer /
monitoring) never reach the endpoint (``ROLE_PRINCIPAL_FORBIDDEN``, api/auth.py); read-only
tokens → 403 ``INSUFFICIENT_SCOPE``.

Guardrails: no new request on trading days inside the post-close agent cycle
(``COPILOT_BLACKOUT_ET``, early-close aware → 409 ``COPILOT_SCHEDULE_WINDOW`` + Retry-After);
text ≤ ``COPILOT_MAX_TEXT_CHARS``; one in-flight copilot run per principal (409
``COPILOT_IN_FLIGHT``); ``RATE_LIMIT_COPILOT`` accepted requests per principal (429); the
single active agent run (409) applies as for every run; the run is stopped after
``COPILOT_RUN_TIMEOUT_SECONDS``. The run's tools are the standard altagi MCP allowlist — the copilot adds no tool, and
``create_experiment``'s catalog validation stays the hard boundary. No new table: the request
is the agent run (``agent_runs.args.request_id``), so it follows the agent-audit retention;
generic run reads (``GET /v1/agent/runs[/{id}]``) show its text only to the requester,
COPILOT_PRINCIPALS and admins (``copilot.redact_run``).
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from alt_agi.agent_tier import copilot, service
from alt_agi.api import ratelimit
from alt_agi.api.auth import Principal, enforce_environment, require_token
from alt_agi.config import settings
from alt_agi.contracts.errors import Conflict, NotFound, RateLimited, ServiceUnavailable, ValidationFailed
from alt_agi.services import copilot as copilot_svc
from alt_agi.services.copilot import (  # re-exported: back-compat (api.intelligence, tests)
    copilot_answer_readable,
    filter_copilot_answers,
    is_copilot_answer,
)
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck

__all__ = ["copilot_answer_readable", "filter_copilot_answers", "is_copilot_answer", "router"]

router = APIRouter(prefix="/v1/copilot", tags=["copilot"])

# Hard ceiling on the body field; the configured cap (COPILOT_MAX_TEXT_CHARS ≤ 10000) is
# checked in the handler so it can be changed without a code change.
_TEXT_CEILING = 10000


class CopilotRequest(BaseModel):
    model_config = {"extra": "forbid"}

    text: str = Field(
        min_length=1,
        max_length=_TEXT_CEILING,
        description="The question or strategy idea in plain English (untrusted data)",
    )
    mode: Literal["propose", "ask", "profile"] = Field(
        "propose",
        description="propose = turn an idea into catalog experiments (strategy-copilot); "
        "ask = answer an operator question from recorded data, read-only "
        "(operator-copilot); profile = answer about one stored profile "
        "(profile-copilot, strategy_id required, no experiments)",
    )
    strategy_id: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[A-Za-z0-9._:-]+$",
        description="Required for mode profile: the persona's strategy_id",
    )


def _key(request: Request, principal: Principal) -> str:
    return principal.name if principal.authenticated else (request.client.host if request.client else "unknown")


def _check_quota(key: str) -> None:
    """429 when the principal's copilot quota is used up (checked, not consumed)."""
    retry_after = ratelimit.peek("copilot", settings.RATE_LIMIT_COPILOT, key)
    if retry_after is not None:
        raise RateLimited(
            headers={"Retry-After": str(retry_after)},
            detail={
                "error": "RATE_LIMITED",
                "bucket": "copilot",
                "limit": settings.RATE_LIMIT_COPILOT,
                "detail": "copilot request limit reached for this principal; retry later",
            },
        )


async def _start_copilot_run(skill: str, args: dict[str, Any], key: str, in_flight: Any) -> str:
    """Start the agent run; agent-tier refusals map to the documented HTTP errors."""
    try:
        return await service.start_run(
            skill,
            args,
            trigger=service.COPILOT_TRIGGER,
            requested_by=key,
            session_date=copilot_svc.session_date(),
            timeout_seconds=settings.COPILOT_RUN_TIMEOUT_SECONDS,
            before_create=in_flight,
        )  # re-checked under the run lock (no double submit race)
    except service.AgentTierDisabled as exc:
        raise ServiceUnavailable(detail=str(exc)) from None
    except (service.UnknownSkill, service.InvalidRunArgs) as exc:
        raise ValidationFailed(detail=str(exc)) from None
    except (service.AgentBusy, service.AgentGatewayBusy) as exc:
        raise Conflict(detail={"error": "AGENT_BUSY", "detail": str(exc)}) from None


@router.post("/requests", status_code=202)
async def create_copilot_request(
    body: CopilotRequest, request: Request, principal: Principal = Depends(require_token)
) -> JSONResponse:
    copilot_svc.require_copilot_principal(principal)
    text = copilot_svc.checked_request_text(body.text)
    environment = settings.AGENT_SCHEDULE_ENVIRONMENT or "paper"
    enforce_environment(principal, environment)
    copilot_svc.check_schedule_window(copilot.blackout_window)
    key = _key(request, principal)
    repo = AgentRunRepo(get_duck())

    async def _in_flight() -> None:
        await copilot_svc.check_not_in_flight(repo, service.COPILOT_TRIGGER, key)

    await _in_flight()
    # quota is checked here but consumed only once a run actually starts (a refused 409 /
    # 429 / 503 below must not use up the principal's copilot requests)
    _check_quota(key)
    if body.mode == "profile" and not body.strategy_id:
        raise ValidationFailed(detail="mode profile needs strategy_id")
    if body.mode != "profile" and body.strategy_id:
        raise ValidationFailed(detail="strategy_id is only accepted for mode profile")
    request_id = copilot.new_request_id()
    args = {
        **copilot.copilot_args(request_id, text, settings.COPILOT_MAX_PROPOSALS, body.mode),
        "environment": environment,
    }
    if body.strategy_id:
        args["strategy_id"] = body.strategy_id
    skill = {
        "ask": service.OPERATOR_COPILOT_SKILL,
        "profile": service.PROFILE_COPILOT_SKILL,
    }.get(body.mode, service.COPILOT_SKILL)
    run_id = await _start_copilot_run(skill, args, key, _in_flight)
    ratelimit.hit("copilot", settings.RATE_LIMIT_COPILOT, key)
    return JSONResponse(
        status_code=202,
        content={
            "request_id": request_id,
            "run_id": run_id,
            "status": "queued",
            "mode": body.mode,
            "links": {"self": f"/v1/copilot/requests/{request_id}", "run": f"/v1/agent/runs/{run_id}"},
        },
    )


@router.get("/requests/{request_id}")
async def get_copilot_request(request_id: str, principal: Principal = Depends(require_token)) -> dict:
    row = await AgentRunRepo(get_duck()).get_by_request(trigger=service.COPILOT_TRIGGER, request_id=request_id)
    if row is None:
        raise NotFound(detail=f"copilot request {request_id!r} not found")
    if not copilot_svc.may_read(principal, row):
        raise copilot_svc.copilot_forbidden(
            principal, "only the requester, ALT_AGI_COPILOT_PRINCIPALS or admin may read copilot requests"
        )
    args = args_raw if isinstance(args_raw := row.get("args"), dict) else {}
    enforce_environment(principal, str(args.get("environment") or settings.AGENT_SCHEDULE_ENVIRONMENT))
    status = copilot_svc.request_status(row)
    answer = await copilot_svc.run_answer(row["run_id"]) if status == "answered" else None
    return copilot_svc.request_view(request_id, row, status, answer)
