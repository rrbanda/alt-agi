"""Agent-tier run orchestration — post-close schedule (AGENT_SCHEDULE) and on-demand skill runs.

The agent tier is OFF the order path. Nothing here runs between the open and the
close on behalf of the ORB decision chain; deterministic records stay the decision of
record and agent output is advisory (AdvisoryAnalysis / experiments).

Provenance flow
---------------
1. ``start_run`` mints an alt-agi run id (``agr_<hex>``) and inserts an ``agent_runs``
   row (status ``queued``) *before* the gateway is called.
2. The run becomes the process-wide *active run* (one at a time — a second request
   gets ``AgentBusy``). The in-process MCP server stamps ``producer_run_id = active
   run id`` on every write tool call, so the agent can neither omit nor forge it; the
   REST layer additionally rejects agent-principal writes whose producer_run_id is not
   an active run (api/provenance.py).
3. The harness submits the run (``session_id`` = alt-agi run id, a fresh conversation)
   and follows the SSE stream to a terminal event under a wall-clock budget.
4. Verification: the run is ``verified`` only if the stream ended ``run.completed``,
   ``GET /v1/runs/{id}`` on the gateway confirms ``completed``, the skill was loaded
   via ``skill_view``, at least one record stamped with the run id exists, and every
   record the run produced is grounded in the run's evidence ledger (every claim cites
   server-minted evidence ids of this run — agent_tier/evidence.py).
   Anything else is stored with ``verified=false`` and an explanatory ``error``.
"""
from __future__ import annotations

from pathlib import Path

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, time as dtime
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi import events as event_bus
from alt_agi.adapters import agent_harness
from alt_agi.config import settings
from alt_agi.market_calendar import is_trading_day
from alt_agi.storage.agent_runs import AgentRunRepo, run_tokens
from alt_agi.storage.duckdb_database import get_duck

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")

# Skills the agent tier may run (directories under skills/). The former ORB hot-path
# skills (market-regime, catalyst-research, opportunity-ranking) are retired.
AGENT_SKILLS = frozenset({
    "session-debrief",
    "performance-evaluation",
    "execution-analysis",
    "portfolio-analysis",
    "quantitative-research",
    "strategy-optimization",
    "regime-review",
    "catalyst-review",
})



class AgentTierDisabled(RuntimeError):
    pass


class AgentBusy(RuntimeError):
    pass


class UnknownSkill(ValueError):
    pass


class AgentBudgetExhausted(RuntimeError):
    pass


@dataclass(frozen=True)
class ActiveRun:
    run_id: str
    skill: str
    model_id: str
    session_date: str | None


_active: ActiveRun | None = None
_lock = asyncio.Lock()
_tasks: set[asyncio.Task] = set()


# (run_id, principal) — the agent principal whose reads are recorded in that run's ledger.
_ledger_owner: tuple[str, str] | None = None


def ledger_run_for(principal: str | None) -> ActiveRun | None:
    """The active run whose evidence ledger ``principal``'s reads are recorded in, or None.

    Only agent principals (ALT_AGI_AGENT_PRINCIPALS) record evidence, and only into their
    own active run: the first agent principal to read during a run binds it; reads by any
    other principal (dashboards, researchers, a second agent identity) are never recorded
    and so can never be cited.
    """
    global _ledger_owner
    from alt_agi.api.provenance import is_agent_principal  # noqa: PLC0415
    run = _active
    if run is None or not is_agent_principal(principal):
        return None
    if _ledger_owner is None or _ledger_owner[0] != run.run_id:
        _ledger_owner = (run.run_id, str(principal))
    return run if _ledger_owner[1] == principal else None


def current_run() -> ActiveRun | None:
    """The run that agent writes are attributed to (None → agent writes are refused).

    The active run is process-global, so api/provenance.py also refuses a write by any
    non-agent principal that cites it (or any ``agr_`` run id) as producer_run_id.
    """
    return _active


def _repo() -> AgentRunRepo:
    return AgentRunRepo(get_duck())


def new_run_id() -> str:
    return f"agr_{uuid.uuid4().hex}"


_SKILLS_ROOT = Path(__file__).resolve().parent.parent.parent / "skills"


def load_skill_text(skill: str) -> str | None:
    """Reviewed skill procedure delivered inline to the agent: the skill's SKILL.md plus
    the shared context, read from alt-agi's own repository (never from the agent).
    Returns None if the skill file is missing (the harness then falls back to skill_view)."""
    if not skill or "/" in skill or skill.startswith(("_", ".")):
        return None
    path = _SKILLS_ROOT / skill / "SKILL.md"
    if not path.is_file():
        return None
    parts = [path.read_text()]
    shared = _SKILLS_ROOT / "_shared" / "context.md"
    if shared.is_file():
        parts.append("\n\n<!-- shared context: skills/_shared/context.md -->\n" + shared.read_text())
    return "".join(parts)


# ── cost controls ────────────────────────────────────────────────────────────

def _et_midnight(now_et: datetime) -> datetime:
    return datetime.combine(now_et.date(), dtime(0, 0), tzinfo=_ET)


async def budget_state(now_et: datetime | None = None) -> dict[str, Any]:
    """Today's (ET) token budget: used by runs started today, remaining, and whether one
    more run fits (a full AGENT_MAX_TOKENS_PER_RUN must fit in the remainder)."""
    now_et = (now_et or datetime.now(_ET)).astimezone(_ET)
    rows = await _repo().usage_since(_et_midnight(now_et))
    used = sum(run_tokens(r["usage"]) for r in rows)
    budget = max(0, settings.AGENT_DAILY_TOKEN_BUDGET)
    per_run = max(0, settings.AGENT_MAX_TOKENS_PER_RUN)
    if budget == 0:
        # Unlimited (default): usage is reported, never used to refuse a run.
        try:
            from alt_agi.observability import AGENT_BUDGET_REMAINING  # noqa: PLC0415
            AGENT_BUDGET_REMAINING.set(-1)
        except Exception:
            pass
        return {"date": now_et.date().isoformat(), "daily_budget_tokens": None,
                "max_tokens_per_run": per_run or None, "used_tokens": used, "remaining_tokens": None,
                "runs_today": len(rows), "can_start_run": True, "unlimited": True}
    remaining = budget - used
    needed = min(per_run, budget) if per_run else 1
    try:
        from alt_agi.observability import AGENT_BUDGET_REMAINING  # noqa: PLC0415
        AGENT_BUDGET_REMAINING.set(max(0, remaining))
    except Exception:
        pass
    return {"date": now_et.date().isoformat(), "daily_budget_tokens": budget,
            "max_tokens_per_run": per_run, "used_tokens": used, "remaining_tokens": max(0, remaining),
            "runs_today": len(rows), "can_start_run": remaining >= needed, "unlimited": False}


def _budget_reason(state: dict[str, Any]) -> str:
    return (f"daily token budget exhausted: {state['used_tokens']} of {state['daily_budget_tokens']} "
            f"tokens used today ({state['date']} ET); {state['remaining_tokens']} left is less than one "
            f"run's cap of {state['max_tokens_per_run']}")


async def start_run(skill: str, args: dict[str, Any], *, trigger: str, requested_by: str,
                    session_date: str | None = None) -> str:
    """Register and launch a run (fire-and-forget). Returns the alt-agi run id.

    Raises AgentBudgetExhausted when one more run does not fit today's token budget.
    """
    global _active
    if not settings.AGENT_URL:
        raise AgentTierDisabled("agent tier disabled — ALT_AGI_AGENT_URL is not set")
    if skill not in AGENT_SKILLS:
        raise UnknownSkill(f"unknown agent skill {skill!r}; allowed: {sorted(AGENT_SKILLS)}")
    async with _lock:
        if _active is not None:
            raise AgentBusy(f"agent run {_active.run_id} ({_active.skill}) is still active")
        budget = await budget_state()
        if not budget["can_start_run"]:
            from alt_agi.observability import AGENT_BUDGET_SKIPS, inc_metric  # noqa: PLC0415
            inc_metric(AGENT_BUDGET_SKIPS, trigger=trigger)
            raise AgentBudgetExhausted(_budget_reason(budget))
        run_id = new_run_id()
        await _repo().create(run_id=run_id, skill=skill, trigger=trigger, args=args,
                             session_date=session_date, requested_by=requested_by)
        _active = ActiveRun(run_id, skill, f"agent:{settings.AGENT_MODEL or 'gateway-default'}", session_date)
    task = asyncio.create_task(_execute(run_id, skill, args))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return run_id


async def _execute(run_id: str, skill: str, args: dict[str, Any]) -> None:
    global _active
    repo = _repo()
    try:
        await repo.update(run_id, status="running")
        _publish("agent_run_started", {"run_id": run_id, "skill": skill})
        result = await agent_harness.run_skill(
            settings.AGENT_URL, settings.AGENT_API_KEY, skill, {**args, "alt_agi_run_id": run_id},
            session_ref=run_id, model=settings.AGENT_MODEL or None,
            total_timeout=settings.AGENT_RUN_TIMEOUT_SECONDS, runs_path=settings.AGENT_RUNS_PATH,
            skill_text=load_skill_text(skill),
        )
        fields = await _verify(run_id, result)
    except Exception as exc:  # never let a run crash the loop
        logger.error("agent_tier: run %s crashed: %s", run_id, exc, exc_info=True)
        fields = {"status": "error", "error": f"internal: {exc}", "verified": False}
    finally:
        _active = None  # writes after this point are refused (run no longer active)
    _account_tokens(run_id, skill, fields)
    try:
        await repo.finish(run_id, **fields)
    except Exception:
        logger.error("agent_tier: failed to record result for run %s", run_id, exc_info=True)
    from alt_agi.observability import AGENT_RUNS, inc_metric  # noqa: PLC0415
    inc_metric(AGENT_RUNS, status=str(fields.get("status") or "error"))
    _publish("agent_run_finished", {"run_id": run_id, "skill": skill,
                                    "status": fields.get("status"),
                                    "verified": fields.get("verified")})
    logger.info("agent_tier: run %s skill=%s status=%s verified=%s", run_id, skill,
                fields.get("status"), fields.get("verified"))


def _account_tokens(run_id: str, skill: str, fields: dict[str, Any]) -> None:
    """Record the run's token usage in runtime and flag runs over the per-run cap.

    ``verified`` is not changed — a costly run can still be a correct one; the flag
    (runtime.over_token_cap + altagi_agent_runs_over_token_cap_total) is for cost review.
    """
    from alt_agi.observability import AGENT_OVER_TOKEN_CAP, AGENT_TOKENS, inc_metric  # noqa: PLC0415
    tokens = run_tokens(fields.get("usage"))
    cap = settings.AGENT_MAX_TOKENS_PER_RUN
    runtime = fields.get("runtime")
    if not isinstance(runtime, dict):
        runtime = fields["runtime"] = {}
    runtime["tokens"] = tokens
    runtime["token_cap"] = cap
    runtime["over_token_cap"] = bool(cap and tokens > cap)
    if tokens:
        inc_metric(AGENT_TOKENS, tokens)
    if runtime["over_token_cap"]:
        inc_metric(AGENT_OVER_TOKEN_CAP)
        logger.warning("agent_tier: run %s (%s) used %d tokens — over the per-run cap of %d",
                       run_id, skill, tokens, cap)


async def _verify(run_id: str, result: agent_harness.RunResult) -> dict[str, Any]:
    produced = await _repo().produced_records(run_id)
    fields: dict[str, Any] = {
        "harness_run_id": result.run_id,
        "status": result.status,
        "usage": result.usage,
        "runtime": {**result.runtime, "elapsed_seconds": result.elapsed_seconds,
                    "events_seen": result.events_seen, "stopped": result.stopped,
                    "tool_errors": result.tool_errors,
                    "skill_sha256": result.skill_sha256},
        "tools_called": result.tools_called,
        "skill_loaded": result.skill_loaded,
        "produced_record_ids": produced,
        "error": result.error,
        "verified": False,
    }
    if result.status != "completed":
        return fields
    problems: list[str] = []
    try:
        status = await agent_harness.get_run_status(
            settings.AGENT_URL, settings.AGENT_API_KEY, result.run_id or "",
            runs_path=settings.AGENT_RUNS_PATH,
        )
        if status.get("status") != "completed":
            problems.append(f"gateway reports status {status.get('status')!r}")
    except Exception as exc:
        problems.append(f"gateway status check failed: {exc}")
    if not result.skill_loaded:
        problems.append("the skill was not delivered inline and skill_view was not observed")
    if not produced:
        problems.append("no records carry this producer_run_id")
    try:
        from alt_agi.agent_tier.evidence import ledger, run_grounding_problems  # noqa: PLC0415
        grounding = await run_grounding_problems(run_id)
        rows = await ledger().list_for_run(run_id)
        fields["runtime"]["evidence_entries"] = len(rows)
        fields["runtime"]["evidence_digest_only"] = sum(1 for r in rows if not r["payload_kept"])
    except Exception as exc:
        grounding = [f"grounding check failed: {exc}"]
    if grounding:
        fields["runtime"]["grounding_problems"] = grounding[:50]
        problems.append(f"{len(grounding)} ungrounded claim/evidence problem(s): {grounding[0]}")
    if problems:
        fields["error"] = "unverified: " + "; ".join(problems)
    else:
        fields["verified"] = True
    return fields


def _publish(event: str, payload: dict[str, Any]) -> None:
    try:
        event_bus.publish_nowait(event, payload, strategy_id=settings.AGENT_SCHEDULE_STRATEGY_ID)
    except Exception:
        pass


async def status_extras() -> dict[str, Any]:
    """Schedule state for GET /v1/agent/status."""
    out: dict[str, Any] = {}
    try:
        out["schedule"] = await schedule_state()
    except Exception as exc:
        out["schedule"] = {"error": str(exc)}
    try:
        out["budget"] = await budget_state()
    except Exception as exc:
        out["budget"] = {"error": str(exc)}
    return out


# ── Post-close schedule ──────────────────────────────────────────────────────

_CLOSE = dtime(16, 0)


@dataclass(frozen=True)
class ScheduleEntry:
    skill: str
    at: dtime

    @property
    def at_et(self) -> str:
        return self.at.strftime("%H:%M")


def parse_schedule(raw: str | None = None) -> list[ScheduleEntry]:
    """Parse ``skill@HH:MM[,skill@HH:MM...]`` (US/Eastern), sorted by time.

    Raises ValueError for unknown skills, skills without a reviewed SKILL.md, malformed
    or pre-close times (the agent never runs while the ORB strategy trades) and
    duplicate skills.
    """
    raw = settings.AGENT_SCHEDULE if raw is None else raw
    entries: list[ScheduleEntry] = []
    for part in (p.strip() for p in raw.split(",")):
        if not part:
            continue
        skill, sep, at = part.partition("@")
        skill, at = skill.strip(), at.strip()
        if not sep or not skill or not at:
            raise ValueError(f"AGENT_SCHEDULE entry {part!r} is not skill@HH:MM")
        if skill not in AGENT_SKILLS:
            raise ValueError(f"AGENT_SCHEDULE skill {skill!r} is not an agent skill {sorted(AGENT_SKILLS)}")
        if load_skill_text(skill) is None:
            raise ValueError(f"AGENT_SCHEDULE skill {skill!r} has no skills/{skill}/SKILL.md")
        try:
            hh, mm = (int(x) for x in at.split(":"))
            t = dtime(hh, mm)
        except ValueError:
            raise ValueError(f"AGENT_SCHEDULE time {at!r} for {skill} is not HH:MM") from None
        if t < _CLOSE:
            raise ValueError(f"AGENT_SCHEDULE time {at} for {skill} is before the 16:00 ET close "
                             "— the agent tier stays off the order path")
        if any(e.skill == skill for e in entries):
            raise ValueError(f"AGENT_SCHEDULE lists {skill!r} twice")
        entries.append(ScheduleEntry(skill, t))
    return sorted(entries, key=lambda e: e.at)


def scheduled_args(skill: str, session_date: str) -> dict[str, Any]:
    return {"session_date": session_date, "strategy_id": settings.AGENT_SCHEDULE_STRATEGY_ID,
            "environment": settings.AGENT_SCHEDULE_ENVIRONMENT}


async def schedule_state(now_et: datetime | None = None) -> dict[str, Any]:
    """Today's schedule with the run (if any) recorded for each entry."""
    now_et = now_et or datetime.now(_ET)
    session_date = now_et.date().isoformat()
    trading = is_trading_day(now_et)
    entries = parse_schedule()
    runs = {r["skill"]: r for r in await _repo().list(session_date=session_date, limit=200)
            if r["trigger"] == "schedule"} if entries else {}
    items = []
    for e in entries:
        run = runs.get(e.skill)
        items.append({"skill": e.skill, "at_et": e.at_et,
                      "due": trading and now_et.time() >= e.at,
                      "run_id": run["run_id"] if run else None,
                      "status": run["status"] if run else None,
                      "verified": run["verified"] if run else None,
                      "error": run["error"] if run else None})
    return {"session_date": session_date, "trading_day": trading, "entries": items}


_schedule_error_logged: str | None = None


async def maybe_start_scheduled(now_et: datetime | None = None) -> str | None:
    """Start the next due, not-yet-started scheduled run for today (one at a time).

    Entries run in time order; while any run is active nothing new starts, so the
    schedule is sequential. A started (or skipped) entry is persisted in agent_runs
    (trigger=schedule, session_date) and never repeated that day.
    """
    global _schedule_error_logged
    now_et = now_et or datetime.now(_ET)
    if not settings.AGENT_URL or not is_trading_day(now_et):
        return None
    try:
        entries = parse_schedule()
    except ValueError as exc:
        if _schedule_error_logged != str(exc):
            logger.error("agent_tier: schedule disabled — %s", exc)
            _schedule_error_logged = str(exc)
        return None
    session_date = now_et.date().isoformat()
    repo = _repo()
    for entry in entries:
        if now_et.time() < entry.at:
            break
        if await repo.exists_for(skill=entry.skill, trigger="schedule", session_date=session_date):
            continue
        if _active is not None:
            return None  # sequential: wait for the active run to finish
        skip = await _schedule_skip_reason(entry, session_date)
        if skip:
            await _record_skipped(entry.skill, scheduled_args(entry.skill, session_date),
                                  session_date=session_date, reason=skip)
            continue
        try:
            return await start_run(entry.skill, scheduled_args(entry.skill, session_date),
                                   trigger="schedule", requested_by="scheduler",
                                   session_date=session_date)
        except AgentBusy:
            return None  # retry next poll
        except AgentBudgetExhausted as exc:   # raced with an on-demand run
            await _record_skipped(entry.skill, scheduled_args(entry.skill, session_date),
                                  session_date=session_date, reason=str(exc))
    return None


async def _schedule_skip_reason(entry: ScheduleEntry, session_date: str) -> str | None:
    """Why a due scheduled entry must be skipped (recorded, not retried), or None."""
    budget = await budget_state()
    if not budget["can_start_run"]:
        from alt_agi.observability import AGENT_BUDGET_SKIPS, inc_metric  # noqa: PLC0415
        inc_metric(AGENT_BUDGET_SKIPS, trigger="schedule")
        return _budget_reason(budget)
    return None


async def _record_skipped(skill: str, args: dict[str, Any], *, session_date: str, reason: str) -> str:
    run_id = new_run_id()
    await _repo().create_skipped(run_id=run_id, skill=skill, trigger="schedule", args=args,
                                 session_date=session_date, requested_by="scheduler", reason=reason)
    from alt_agi.observability import AGENT_RUNS, inc_metric  # noqa: PLC0415
    inc_metric(AGENT_RUNS, status="skipped")
    _publish("agent_run_skipped", {"run_id": run_id, "skill": skill, "reason": reason})
    logger.warning("agent_tier: scheduled %s skipped for %s — %s", skill, session_date, reason)
    return run_id


async def run_scheduler() -> None:
    """Background loop (always started): gateway probe, agent metrics and — when
    AGENT_URL is set — the post-close schedule."""
    try:
        n = await _repo().mark_orphans()
        if n:
            logger.warning("agent_tier: marked %d orphaned run(s) as error", n)
    except Exception:
        logger.warning("agent_tier: orphan sweep failed", exc_info=True)
    from alt_agi.agent_tier import gateway  # noqa: PLC0415
    while True:
        try:
            await gateway.probe()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("agent_tier: gateway probe error", exc_info=True)
        try:
            from alt_agi.agent_tier.value import refresh_metrics  # noqa: PLC0415
            await refresh_metrics()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("agent_tier: metrics refresh failed", exc_info=True)
        try:
            run_id = await maybe_start_scheduled()
            if run_id:
                logger.info("agent_tier: scheduled run started run=%s", run_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("agent_tier: scheduler error", exc_info=True)
        await asyncio.sleep(settings.AGENT_POLL_INTERVAL_SECONDS)


async def shutdown() -> None:
    for task in list(_tasks):
        task.cancel()
    for task in list(_tasks):
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
