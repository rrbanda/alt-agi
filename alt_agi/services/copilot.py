"""Strategy / operator copilot use cases that do not depend on HTTP.

Who may ask and who may read (the rules ``api/copilot.py`` documents), the request-text
and schedule-window guards, and the views of a copilot request / answer. Starting the
agent run, rate limiting and the HTTP status of a refused run stay in the router (they
are interface wiring around ``agent_tier.service``; the blackout window is injected).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, UTC
from typing import Any
from urllib.parse import quote

from alt_agi.services import copilot_requests as copilot
from alt_agi.config import settings
from alt_agi.config.roles import Role, role_registry
from alt_agi.contracts.errors import Conflict, Forbidden, ValidationFailed
from alt_agi.market_calendar import is_trading_day, now_et, previous_trading_day
from alt_agi.services.principals import Principal
from alt_agi.services.provenance import deterministic_producers, is_agent_principal
from alt_agi.storage.agent_runs import ACTIVE_STATUSES, AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.experiment_loop import ExperimentLoopRepo
from alt_agi.storage.repos.agent_records import AgentRecordQueries


def copilot_forbidden(principal: Principal, detail: str) -> Forbidden:
    return Forbidden(detail={"error": "COPILOT_FORBIDDEN", "principal": principal.name, "detail": detail})


def require_copilot_principal(principal: Principal) -> None:
    """403 COPILOT_FORBIDDEN unless ``principal`` may start copilot runs."""
    if not principal.authenticated:  # test / fixture environments (auth skipped)
        return
    if is_agent_principal(principal.name):
        raise copilot_forbidden(
            principal, "agent principals may not start copilot runs (an agent must not spawn its own runs)"
        )
    if principal.name in deterministic_producers():
        raise copilot_forbidden(principal, "deterministic producers (the pipeline identity) may not start copilot runs")
    if principal.name not in role_registry().names(Role.COPILOT) and not principal.has("admin"):
        raise copilot_forbidden(
            principal, "only principals listed in ALT_AGI_COPILOT_PRINCIPALS (or admin) may use the Strategy Copilot"
        )


def may_read(principal: Principal, row: dict[str, Any]) -> bool:
    if not principal.authenticated:
        return True
    if is_agent_principal(principal.name):
        return False
    return (
        principal.name == row.get("requested_by")
        or principal.has("admin")
        or principal.name in role_registry().names(Role.COPILOT)
    )


def is_copilot_answer(row: dict[str, Any]) -> bool:
    typed = typed_raw if isinstance(typed_raw := row.get("typed_output"), dict) else {}
    return row.get("typed_output_type") == "AdvisoryAnalysis" and typed.get("analysis_kind") == copilot.COPILOT_KIND


async def copilot_answer_readable(principal: Any, row: dict[str, Any]) -> bool:
    """The GET /v1/copilot/requests rule (``may_read``) for a COPILOT_ANSWER intelligence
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
    if not may_read(principal, run or {}):
        return False
    args = args_raw if isinstance(args_raw := (run or {}).get("args"), dict) else {}
    env = args.get("environment") or (row.get("context") or {}).get("environment")
    return principal.can_access_environment(str(env)) if env else True


async def filter_copilot_answers(principal: Any, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if await copilot_answer_readable(principal, r)]


def session_date() -> str:
    """The run's session date: today (ET) on a trading day, else the previous trading day."""
    today = now_et().date()
    return (today if is_trading_day(today) else previous_trading_day(today)).isoformat()


def checked_request_text(raw: str) -> str:
    """The sanitized request text; 422 when empty or over COPILOT_MAX_TEXT_CHARS."""
    text = copilot.sanitize_request_text(raw)
    if not text:
        raise ValidationFailed(detail="text is empty")
    if len(raw) > settings.COPILOT_MAX_TEXT_CHARS:
        raise ValidationFailed(
            detail={
                "error": "COPILOT_TEXT_TOO_LONG",
                "max_chars": settings.COPILOT_MAX_TEXT_CHARS,
                "detail": f"text is {len(raw)} characters; at most {settings.COPILOT_MAX_TEXT_CHARS}",
            },
        )
    return text


BlackoutWindow = Callable[[datetime], "tuple[datetime, datetime] | None"]


def check_schedule_window(blackout_window: BlackoutWindow) -> None:
    """409 COPILOT_SCHEDULE_WINDOW (+ Retry-After) inside the post-close agent cycle.
    ``blackout_window`` is the agent tier's schedule-aware window (injected by the router)."""
    now = now_et()
    window = blackout_window(now)
    if window is None:
        return
    retry = max(1, int((window[1] - now).total_seconds()))
    raise Conflict(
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


async def check_not_in_flight(repo: AgentRunRepo, trigger: str, key: str) -> None:
    """409 COPILOT_IN_FLIGHT while one of ``key``'s copilot runs is still active."""
    if await repo.active_count(trigger=trigger, requested_by=key):
        raise Conflict(
            detail={
                "error": "COPILOT_IN_FLIGHT",
                "detail": "a copilot request of yours is still running — poll it, then ask again",
            },
        )


def request_status(row: dict[str, Any]) -> str:
    st = row.get("status")
    if st in ACTIVE_STATUSES:
        return str(st)
    if st == "completed":
        return "answered" if row.get("verified") else "unverified"
    return "failed"


async def _proposal_view(loop: ExperimentLoopRepo, p: dict[str, Any]) -> dict[str, Any]:
    exp_id = str(p.get("experiment_id"))
    exp = await loop.get(exp_id) or {}
    enc = quote(exp_id, safe="")
    return {
        **p,
        "experiment_status": exp.get("status"),
        "catalog_version": exp.get("catalog_version"),
        "proof_card_url": f"/v1/experiments/{enc}/proof",
        "experiment_url": f"/v1/experiments/{enc}",
    }


async def run_answer(run_id: str) -> dict[str, Any] | None:
    db = get_duck()
    row = await AgentRecordQueries(db).latest_analysis(run_id, copilot.COPILOT_KIND)
    if row is None:
        return None
    typed = json.loads(row[1]) if isinstance(row[1], str) else row[1]
    answer = copilot.answer_from_record(typed)
    if answer is None:
        return None
    loop = ExperimentLoopRepo(db)
    proposals = [await _proposal_view(loop, p) for p in answer.get("proposals") or []]
    return {**answer, "proposals": proposals, "intelligence_id": row[0]}


_ASK_NOTE = "Operator answers are read-only and cite the records they come from; nothing is applied to trading."
_PROPOSE_NOTE = (
    "Proposals are experiments queued for a deterministic backtest; verdicts come from the "
    "experiment loop (proof card), never from the copilot. Nothing is applied to trading."
)


def request_view(request_id: str, row: dict[str, Any], status: str, answer: dict[str, Any] | None) -> dict[str, Any]:
    """GET /v1/copilot/requests/{id} body for an authorised reader."""
    args = args_raw if isinstance(args_raw := row.get("args"), dict) else {}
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
        "note": _ASK_NOTE if args.get("mode") == "ask" else _PROPOSE_NOTE,
        "links": {"run": f"/v1/agent/runs/{row['run_id']}"},
        "generated_at": datetime.now(UTC).isoformat(),
    }
