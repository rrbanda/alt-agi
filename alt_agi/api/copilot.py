"""Strategy Copilot — on-demand natural-language strategy questions / ideas.

POST /v1/copilot/requests       (write + COPILOT_PRINCIPALS or admin) — {"text"} → 202
     {request_id, run_id, status}: starts a ``strategy-copilot`` agent run through the normal
     harness (agent_tier/service.start_run, trigger ``copilot``) with the text as labelled,
     untrusted data in the run args.
GET  /v1/copilot/requests/{id}  (read + the requester, COPILOT_PRINCIPALS or admin) — status and,
     once the run is verified, the CopilotAnswer with links to each experiment's proof card.

Who may ask (``_require_copilot_principal``): a write-capable human / UI identity — a name in
``COPILOT_PRINCIPALS`` (default ``alt-ui``) or an admin-scoped principal. Agent principals
(hermes: the agent must not spawn its own runs), deterministic producers (the pipeline
identity) → 403 ``COPILOT_FORBIDDEN``; role principals (runner / promoter / issue filer /
monitoring) never reach the endpoint (``ROLE_PRINCIPAL_FORBIDDEN``, api/auth.py); read-only
tokens → 403 ``INSUFFICIENT_SCOPE``.

Guardrails: no new request on trading days inside the post-close agent cycle
(``COPILOT_BLACKOUT_ET``, early-close aware → 409 ``COPILOT_SCHEDULE_WINDOW`` + Retry-After);
text ≤ ``COPILOT_MAX_TEXT_CHARS``; one in-flight copilot run per principal (409
``COPILOT_IN_FLIGHT``); ``RATE_LIMIT_COPILOT`` accepted requests per principal (429); the
daily token budget (429), the per-run token cap flag and the single active agent run (409)
apply as for every run; the run is stopped after ``COPILOT_RUN_TIMEOUT_SECONDS``. The run's
tools are the standard altagi MCP allowlist — the copilot adds no tool, and
``create_experiment``'s catalog validation stays the hard boundary. No new table: the request
is the agent run (``agent_runs.args.request_id``), so it follows the agent-audit retention;
generic run reads (``GET /v1/agent/runs[/{id}]``) show its text only to the requester,
COPILOT_PRINCIPALS and admins (``copilot.redact_run``).
"""

from __future__ import annotations

import json
from datetime import datetime, UTC
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from alt_agi.contracts.errors import NotFound
from alt_agi.agent_tier import copilot, service
from alt_agi.api import ratelimit
from alt_agi.api.auth import Principal, enforce_environment, require_token
from alt_agi.api.provenance import deterministic_producers, is_agent_principal
from alt_agi.config import settings
from alt_agi.market_calendar import is_trading_day, now_et, previous_trading_day
from alt_agi.storage.agent_runs import ACTIVE_STATUSES, AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.experiment_loop import ExperimentLoopRepo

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
    mode: Literal["propose", "ask"] = Field(
        "propose",
        description="propose = turn an idea into catalog experiments (strategy-copilot); "
        "ask = answer an operator question from recorded data, read-only "
        "(operator-copilot)",
    )


def _forbidden(principal: Principal, detail: str) -> HTTPException:
    return HTTPException(
        status_code=403, detail={"error": "COPILOT_FORBIDDEN", "principal": principal.name, "detail": detail}
    )


def _require_copilot_principal(principal: Principal) -> None:
    if not principal.authenticated:  # test / fixture environments (auth skipped)
        return
    if is_agent_principal(principal.name):
        raise _forbidden(
            principal, "agent principals may not start copilot runs (an agent must not spawn its own runs)"
        )
    if principal.name in deterministic_producers():
        raise _forbidden(principal, "deterministic producers (the pipeline identity) may not start copilot runs")
    if principal.name not in settings.copilot_principals and not principal.has("admin"):
        raise _forbidden(
            principal, "only principals listed in ALT_AGI_COPILOT_PRINCIPALS (or admin) may use the Strategy Copilot"
        )


def _may_read(principal: Principal, row: dict[str, Any]) -> bool:
    if not principal.authenticated:
        return True
    if is_agent_principal(principal.name):
        return False
    return (
        principal.name == row.get("requested_by")
        or principal.has("admin")
        or principal.name in settings.copilot_principals
    )


def is_copilot_answer(row: dict[str, Any]) -> bool:
    typed = typed_raw if isinstance(typed_raw := row.get("typed_output"), dict) else {}
    return row.get("typed_output_type") == "AdvisoryAnalysis" and typed.get("analysis_kind") == copilot.COPILOT_KIND


async def copilot_answer_readable(principal: Any, row: dict[str, Any]) -> bool:
    """The GET /v1/copilot/requests rule (``_may_read``) for a COPILOT_ANSWER intelligence
    record read through /v1/intelligence: requester, COPILOT_PRINCIPALS or admin; never an
    agent. The requester comes from the answering run (fail closed: unknown run → only
    admin / copilot principals). Non-copilot records are always readable here."""
    if not is_copilot_answer(row):
        return True
    if not isinstance(principal, Principal):
        return False
    run = None
    if principal.authenticated and row.get("producer_run_id"):
        run = await AgentRunRepo(get_duck()).get(str(row["producer_run_id"]))
    if not _may_read(principal, run or {}):
        return False
    args = args_raw if isinstance(args_raw := (run or {}).get("args"), dict) else {}
    env = args.get("environment") or (row.get("context") or {}).get("environment")
    return principal.can_access_environment(str(env)) if env else True


async def filter_copilot_answers(principal: Any, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if await copilot_answer_readable(principal, r)]


def _session_date() -> str:
    """The run's session date: today (ET) on a trading day, else the previous trading day."""
    today = now_et().date()
    return (today if is_trading_day(today) else previous_trading_day(today)).isoformat()


def _key(request: Request, principal: Principal) -> str:
    return principal.name if principal.authenticated else (request.client.host if request.client else "unknown")


@router.post("/requests", status_code=202)
async def create_copilot_request(
    body: CopilotRequest, request: Request, principal: Principal = Depends(require_token)
) -> JSONResponse:
    _require_copilot_principal(principal)
    text = copilot.sanitize_request_text(body.text)
    if not text:
        raise HTTPException(status_code=422, detail="text is empty")
    if len(body.text) > settings.COPILOT_MAX_TEXT_CHARS:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "COPILOT_TEXT_TOO_LONG",
                "max_chars": settings.COPILOT_MAX_TEXT_CHARS,
                "detail": f"text is {len(body.text)} characters; at most {settings.COPILOT_MAX_TEXT_CHARS}",
            },
        )
    environment = settings.AGENT_SCHEDULE_ENVIRONMENT or "paper"
    enforce_environment(principal, environment)
    now = now_et()
    window = copilot.blackout_window(now)
    if window is not None:
        retry = max(1, int((window[1] - now).total_seconds()))
        raise HTTPException(
            status_code=409,
            headers={"Retry-After": str(retry)},
            detail={
                "error": "COPILOT_SCHEDULE_WINDOW",
                "window_et": [window[0].strftime("%H:%M"), window[1].strftime("%H:%M")],
                "retry_after": window[1].isoformat(),
                "retry_after_seconds": retry,
                "detail": "the scheduled post-close agent cycle is running — ask again after "
                f"{window[1].strftime('%H:%M')} ET",
            },
        )
    key = _key(request, principal)
    repo = AgentRunRepo(get_duck())

    async def _in_flight() -> None:
        if await repo.active_count(trigger=service.COPILOT_TRIGGER, requested_by=key):
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "COPILOT_IN_FLIGHT",
                    "detail": "a copilot request of yours is still running — poll it, then ask again",
                },
            )

    await _in_flight()
    # quota is checked here but consumed only once a run actually starts (a refused 409 /
    # 429 / 503 below must not use up the principal's copilot requests)
    retry_after = ratelimit.peek("copilot", settings.RATE_LIMIT_COPILOT, key)
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            headers={"Retry-After": str(retry_after)},
            detail={
                "error": "RATE_LIMITED",
                "bucket": "copilot",
                "limit": settings.RATE_LIMIT_COPILOT,
                "detail": "copilot request limit reached for this principal; retry later",
            },
        )
    request_id = copilot.new_request_id()
    args = {
        **copilot.copilot_args(request_id, text, settings.COPILOT_MAX_PROPOSALS, body.mode),
        "environment": environment,
    }
    skill = service.OPERATOR_COPILOT_SKILL if body.mode == "ask" else service.COPILOT_SKILL
    try:
        run_id = await service.start_run(
            skill,
            args,
            trigger=service.COPILOT_TRIGGER,
            requested_by=key,
            session_date=_session_date(),
            timeout_seconds=settings.COPILOT_RUN_TIMEOUT_SECONDS,
            before_create=_in_flight,
        )  # re-checked under the run lock (no double submit race)
    except service.AgentTierDisabled as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except (service.UnknownSkill, service.InvalidRunArgs) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except (service.AgentBusy, service.AgentGatewayBusy) as exc:
        raise HTTPException(status_code=409, detail={"error": "AGENT_BUSY", "detail": str(exc)}) from None
    except service.AgentBudgetExhausted as exc:
        raise HTTPException(status_code=429, detail={"error": "AGENT_BUDGET_EXHAUSTED", "detail": str(exc)}) from None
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


def _status(row: dict[str, Any]) -> str:
    st = row.get("status")
    if st in ACTIVE_STATUSES:
        return str(st)
    if st == "completed":
        return "answered" if row.get("verified") else "unverified"
    return "failed"


async def _answer(run_id: str) -> dict[str, Any] | None:
    db = get_duck()

    def _do():
        return db._db.execute(
            "SELECT intelligence_id, typed_output FROM intelligence WHERE producer_run_id=? "
            "AND typed_output_type='AdvisoryAnalysis' AND json_extract_string(typed_output, '$.analysis_kind')=? "
            "ORDER BY recorded_at DESC LIMIT 1",
            [run_id, copilot.COPILOT_KIND],
        ).fetchone()

    row = await db.run_async(_do)
    if row is None:
        return None
    typed = json.loads(row[1]) if isinstance(row[1], str) else row[1]
    answer = copilot.answer_from_record(typed)
    if answer is None:
        return None
    loop = ExperimentLoopRepo(db)
    proposals = []
    for p in answer.get("proposals") or []:
        exp_id = str(p.get("experiment_id"))
        exp = await loop.get(exp_id) or {}
        enc = quote(exp_id, safe="")
        proposals.append(
            {
                **p,
                "experiment_status": exp.get("status"),
                "catalog_version": exp.get("catalog_version"),
                "proof_card_url": f"/v1/experiments/{enc}/proof",
                "experiment_url": f"/v1/experiments/{enc}",
            }
        )
    return {**answer, "proposals": proposals, "intelligence_id": row[0]}


@router.get("/requests/{request_id}")
async def get_copilot_request(request_id: str, principal: Principal = Depends(require_token)) -> dict:
    row = await AgentRunRepo(get_duck()).get_by_request(trigger=service.COPILOT_TRIGGER, request_id=request_id)
    if row is None:
        raise NotFound(detail=f"copilot request {request_id!r} not found")
    if not _may_read(principal, row):
        raise _forbidden(principal, "only the requester, ALT_AGI_COPILOT_PRINCIPALS or admin may read copilot requests")
    args = args_raw if isinstance(args_raw := row.get("args"), dict) else {}
    enforce_environment(principal, str(args.get("environment") or settings.AGENT_SCHEDULE_ENVIRONMENT))
    status = _status(row)
    answer = await _answer(row["run_id"]) if status == "answered" else None
    return {
        "request_id": request_id,
        "run_id": row["run_id"],
        "status": status,
        "run_status": row.get("status"),
        "verified": bool(row.get("verified")),
        "requested_by": row.get("requested_by"),
        "text": copilot.request_text(args),
        "mode": args.get("mode") or "propose",
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "error": (str(row.get("error"))[:1000] if row.get("error") else None),
        "answer": answer,
        "advisory_only": True,
        "note": (
            "Operator answers are read-only and cite the records they come from; nothing is applied to trading."
            if args.get("mode") == "ask"
            else "Proposals are experiments queued for a deterministic backtest; verdicts come from the "
            "experiment loop (proof card), never from the copilot. Nothing is applied to trading."
        ),
        "links": {"run": f"/v1/agent/runs/{row['run_id']}"},
        "generated_at": datetime.now(UTC).isoformat(),
    }
