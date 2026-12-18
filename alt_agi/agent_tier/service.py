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
4. Verification — what ``verified=true`` means (``_verify``), all of:
   a. the stream (or, after a drop, the status poll) ended ``completed`` and
      ``GET /v1/runs/{id}`` on the gateway confirms ``completed``;
   b. the reviewed skill text was delivered inline (or skill_view was observed);
   c. the run published at least one record of the kind its skill is expected to
      produce (agent_tier/skill_outputs.py — e.g. session-debrief → AdvisoryAnalysis
      SESSION_DEBRIEF), OR it ended with a legitimate no-op (``report_no_op``: the
      skill's relevant list reads for the run's date returned zero rows, re-checked
      here) and published nothing; ``outcome`` = ``published`` | ``no_op``;
   d. every record the run produced passes the REST checks again against the run's
      evidence ledger (agent_tier/evidence.py): claims cite this run's evidence ids,
      evidence[] matches the ledger, numbers in summaries / statements appear in the
      cited evidence, ExecutionAnalysis numbers equal the cited analytics output, and
      skill / session_date / strategy / environment match the run.
   ``verified`` does NOT mean the analysis is right — only that it is attributable,
   grounded and of the expected kind. Whether it is useful is measured by human
   review of findings (agent_tier/value.py).
   Anything else is stored with ``verified=false`` and an explanatory ``error``.
"""

from __future__ import annotations

from pathlib import Path

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, time as dtime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi import events as event_bus
from alt_agi.adapters import agent_harness
from alt_agi.config import settings
from alt_agi.market_calendar import is_trading_day
from alt_agi.storage.agent_runs import AgentRunRepo, run_tokens
from alt_agi.storage.duckdb_database import get_duck


def _as_dict(value: Any) -> dict[str, Any]:
    """``value`` if it is a dict, else a new empty dict."""
    return value if isinstance(value, dict) else {}


logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")

# Skills the agent tier may run (directories under skills/). The former ORB hot-path
# skills (market-regime, catalyst-research, opportunity-ranking) are retired.
AGENT_SKILLS = frozenset(
    {
        "session-debrief",
        "performance-evaluation",
        "execution-analysis",
        "portfolio-analysis",
        "quantitative-research",
        "strategy-optimization",
        "regime-review",
        "catalyst-review",
        "pipeline-audit",
        "strategy-copilot",
        "operator-copilot",
    }
)

# Runs only through POST /v1/copilot/requests (trigger "copilot"): it needs a request id and
# the user's text, so it is neither schedulable nor startable via POST /v1/agent/runs.
COPILOT_SKILL = "strategy-copilot"
# Operator Copilot (mode "ask"): read-only answers to operator questions over recorded data.
OPERATOR_COPILOT_SKILL = "operator-copilot"
COPILOT_SKILLS = frozenset({COPILOT_SKILL, OPERATOR_COPILOT_SKILL})
COPILOT_TRIGGER = "copilot"


class AgentTierDisabled(RuntimeError):
    pass


class AgentBusy(RuntimeError):
    pass


class UnknownSkill(ValueError):
    pass


class AgentBudgetExhausted(RuntimeError):
    pass


class AgentGatewayBusy(RuntimeError):
    """The gateway still runs a harness run alt-agi considers finished (stop failed,
    crash) — starting another would interleave two agents on one hermes token."""


class InvalidRunArgs(ValueError):
    pass


class NoOpRefused(ValueError):
    pass


@dataclass(frozen=True)
class ActiveRun:
    run_id: str
    skill: str
    model_id: str
    session_date: str | None
    strategy_id: str = "ALT-ORB-01"
    environment: str = "paper"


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
        return {
            "date": now_et.date().isoformat(),
            "daily_budget_tokens": None,
            "max_tokens_per_run": per_run or None,
            "used_tokens": used,
            "remaining_tokens": None,
            "runs_today": len(rows),
            "can_start_run": True,
            "unlimited": True,
        }
    remaining = budget - used
    needed = min(per_run, budget) if per_run else 1
    try:
        from alt_agi.observability import AGENT_BUDGET_REMAINING  # noqa: PLC0415

        AGENT_BUDGET_REMAINING.set(max(0, remaining))
    except Exception:
        pass
    return {
        "date": now_et.date().isoformat(),
        "daily_budget_tokens": budget,
        "max_tokens_per_run": per_run,
        "used_tokens": used,
        "remaining_tokens": max(0, remaining),
        "runs_today": len(rows),
        "can_start_run": remaining >= needed,
        "unlimited": False,
    }


def _budget_reason(state: dict[str, Any]) -> str:
    return (
        f"daily token budget exhausted: {state['used_tokens']} of {state['daily_budget_tokens']} "
        f"tokens used today ({state['date']} ET); {state['remaining_tokens']} left is less than one "
        f"run's cap of {state['max_tokens_per_run']}"
    )


def normalize_args(skill: str, args: dict[str, Any], session_date: str | None) -> dict[str, Any]:
    """Run args with the scope made explicit: strategy_id, environment (paper|live) and
    session_date. These are the values every record of the run is stamped with."""
    out = dict(args)
    out.setdefault("strategy_id", settings.AGENT_SCHEDULE_STRATEGY_ID or "ALT-ORB-01")
    out.setdefault("environment", settings.AGENT_SCHEDULE_ENVIRONMENT or "paper")
    if session_date:
        out.setdefault("session_date", session_date)
    if out["environment"] not in ("paper", "live"):
        raise InvalidRunArgs(f"environment must be paper or live, got {out['environment']!r}")
    allowed = agent_principal_environments()
    if allowed is not None and out["environment"] not in allowed:
        raise InvalidRunArgs(
            f"environment {out['environment']!r} is outside the agent principal's "
            f"environments {sorted(allowed)} — its reads and writes would be refused"
        )
    if out.get("session_date") and session_date and out["session_date"] != session_date:
        raise InvalidRunArgs("args.session_date and session_date differ")
    return out


def agent_principal_environments() -> frozenset[str] | None:
    """Union of the environments lists of the agent principals' tokens (None = unrestricted)."""
    from alt_agi.api.auth import configured_tokens  # noqa: PLC0415
    from alt_agi.api.provenance import agent_principals  # noqa: PLC0415

    try:
        entries = [e for e in configured_tokens() if e.name in agent_principals()]
    except Exception:
        return None
    if not entries or any(e.environments is None for e in entries):
        return None
    out: set[str] = set()
    for e in entries:
        out |= set(e.environments or ())
    return frozenset(out)


_confirmed_idle: set[str] = set()  # harness run ids the gateway reported terminal


async def gateway_stray_run() -> str | None:
    """A harness run alt-agi started earlier (recent, not completed normally) that the
    gateway still reports active, or None. Best-effort: a status call that fails does
    not block (the gateway may be down; the run itself will then fail to submit).

    Limitation: the Hermes API has no "list runs" endpoint, so runs started on the
    gateway by anyone else are not visible here (see docs: the hermes token is for
    alt-agi-started runs only)."""
    since = datetime.now(_ET) - timedelta(seconds=max(3600.0, 2 * settings.AGENT_RUN_TIMEOUT_SECONDS))
    for row in await _repo().recent_unconfirmed(since):
        hid = row["harness_run_id"]
        if hid in _confirmed_idle:
            continue
        try:
            st = await agent_harness.get_run_status(
                settings.AGENT_URL, settings.AGENT_API_KEY, hid, runs_path=settings.AGENT_RUNS_PATH
            )
        except Exception:
            continue
        status = str(st.get("status") or "")
        if status in agent_harness.ACTIVE_GATEWAY_STATUSES:
            await agent_harness.stop_run(
                settings.AGENT_URL, settings.AGENT_API_KEY, hid, runs_path=settings.AGENT_RUNS_PATH
            )
            return (
                f"gateway still reports harness run {hid} (agent run {row['run_id']}) as {status!r}; "
                "stop requested — not starting another run until it ends"
            )
        _confirmed_idle.add(hid)
    return None


async def start_run(
    skill: str,
    args: dict[str, Any],
    *,
    trigger: str,
    requested_by: str,
    session_date: str | None = None,
    timeout_seconds: float | None = None,
    before_create=None,
) -> str:
    """Register and launch a run (fire-and-forget). Returns the alt-agi run id.

    Raises AgentBudgetExhausted when one more run does not fit today's token budget,
    AgentGatewayBusy when the gateway still runs an earlier harness run, InvalidRunArgs
    for an environment outside paper/live or the agent principal's environments.
    ``timeout_seconds`` shortens the run's wall clock (never beyond AGENT_RUN_TIMEOUT_SECONDS).
    ``before_create`` (async, optional) runs under the run lock right before the run row is
    inserted — a caller-specific admission check (the copilot's per-principal in-flight limit).
    """
    global _active
    if not settings.AGENT_URL:
        raise AgentTierDisabled("agent tier disabled — ALT_AGI_AGENT_URL is not set")
    if skill not in AGENT_SKILLS:
        raise UnknownSkill(f"unknown agent skill {skill!r}; allowed: {sorted(AGENT_SKILLS)}")
    if (skill in COPILOT_SKILLS) != (trigger == COPILOT_TRIGGER):
        raise InvalidRunArgs(
            f"skill {skill!r} runs only through POST /v1/copilot/requests"
            if skill in COPILOT_SKILLS
            else f"trigger {COPILOT_TRIGGER!r} is reserved for the copilot skills {sorted(COPILOT_SKILLS)}"
        )
    timeout = settings.AGENT_RUN_TIMEOUT_SECONDS
    if timeout_seconds is not None:
        timeout = min(timeout, max(1.0, float(timeout_seconds)))
    args = normalize_args(skill, args, session_date)
    session_date = session_date or args.get("session_date")
    async with _lock:
        if _active is not None:
            raise AgentBusy(f"agent run {_active.run_id} ({_active.skill}) is still active")
        budget = await budget_state()
        if not budget["can_start_run"]:
            from alt_agi.observability import AGENT_BUDGET_SKIPS, inc_metric  # noqa: PLC0415

            inc_metric(AGENT_BUDGET_SKIPS, trigger=trigger)
            raise AgentBudgetExhausted(_budget_reason(budget))
        stray = await gateway_stray_run()
        if stray:
            raise AgentGatewayBusy(stray)
        if before_create is not None:
            await before_create()
        run_id = new_run_id()
        await _repo().create(
            run_id=run_id, skill=skill, trigger=trigger, args=args, session_date=session_date, requested_by=requested_by
        )
        _active = ActiveRun(
            run_id,
            skill,
            f"agent:{settings.AGENT_MODEL or 'gateway-default'}",
            session_date,
            str(args["strategy_id"]),
            str(args["environment"]),
        )
    task = asyncio.create_task(_execute(run_id, skill, args, timeout=timeout))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return run_id


async def _execute(run_id: str, skill: str, args: dict[str, Any], *, timeout: float | None = None) -> None:
    global _active
    repo = _repo()

    async def _submitted(harness_run_id: str) -> None:
        # Persist the gateway's run id immediately: a crash from here on still leaves a
        # stoppable id for the orphan sweep (H3).
        await repo.update(run_id, harness_run_id=harness_run_id)

    try:
        await repo.update(run_id, status="running")
        _publish("agent_run_started", {"run_id": run_id, "skill": skill, "environment": args.get("environment")})
        result = await agent_harness.run_skill(
            settings.AGENT_URL,
            settings.AGENT_API_KEY,
            skill,
            {**args, "alt_agi_run_id": run_id},
            session_ref=run_id,
            model=settings.AGENT_MODEL or None,
            total_timeout=timeout or settings.AGENT_RUN_TIMEOUT_SECONDS,
            runs_path=settings.AGENT_RUNS_PATH,
            skill_text=load_skill_text(skill),
            on_submitted=_submitted,
        )
        fields = await _verify(run_id, result)
    except asyncio.CancelledError:
        # Graceful shutdown: the harness has already asked the gateway to stop the run.
        # Recorded like an orphan (status error + "shutdown:") so the scheduled slot is
        # retried after the restart instead of being lost for the day.
        _active = None
        from alt_agi.storage.agent_runs import SHUTDOWN_PREFIX  # noqa: PLC0415

        try:
            produced = await asyncio.shield(repo.produced_records(run_id))
        except BaseException:
            produced = []
        try:
            await asyncio.shield(
                repo.finish(
                    run_id,
                    status="error",
                    verified=False,
                    produced_record_ids=produced,
                    error=f"{SHUTDOWN_PREFIX} alt-agi shut down while the run was active (gateway run stop requested)",
                )
            )
        except BaseException:
            pass
        raise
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
    _publish(
        "agent_run_finished",
        {
            "run_id": run_id,
            "skill": skill,
            "environment": args.get("environment"),
            "status": fields.get("status"),
            "verified": fields.get("verified"),
            "outcome": fields.get("outcome"),
        },
    )
    logger.info(
        "agent_tier: run %s skill=%s status=%s verified=%s outcome=%s",
        run_id,
        skill,
        fields.get("status"),
        fields.get("verified"),
        fields.get("outcome"),
    )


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
        logger.warning(
            "agent_tier: run %s (%s) used %d tokens — over the per-run cap of %d", run_id, skill, tokens, cap
        )


async def _produced_intelligence(run_id: str) -> list[dict[str, Any]]:
    db = get_duck()

    def _do():
        return db._db.execute(
            "SELECT intelligence_id, skill_name, typed_output_type, typed_output FROM intelligence "
            "WHERE producer_run_id=?",
            [run_id],
        ).fetchall()

    out = []
    for iid, skill, tot, typed in await db.run_async(_do):
        if isinstance(typed, str):
            try:
                typed = json.loads(typed)
            except ValueError:
                typed = None
        out.append({"intelligence_id": iid, "skill_name": skill, "typed_output_type": tot, "typed_output": typed})
    return out


async def no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    """Why a no-op outcome is not justified by the run's ledger ([] when it is)."""
    from alt_agi.agent_tier.evidence import ledger, load_run_scope  # noqa: PLC0415
    from alt_agi.agent_tier.skill_outputs import spec_for  # noqa: PLC0415

    scope = await load_run_scope(run_id)
    if scope is None:
        return [f"unknown run {run_id!r}"]
    spec = spec_for(scope.skill)
    if spec is not None and spec.no_op_rule == "experiment_queue":
        from alt_agi.agent_tier.experiment_no_op import experiment_queue_no_op_problems  # noqa: PLC0415

        return await experiment_queue_no_op_problems(run_id, evidence_ids)
    if spec is None or not spec.no_op_reads:
        return [f"skill {scope.skill!r} has no no-op outcome — publish its analysis"]
    entries = await ledger().get_many(list(dict.fromkeys(evidence_ids)))
    own = [e for e in entries.values() if e["run_id"] == run_id]
    unknown = [i for i in evidence_ids if i not in entries or entries[i]["run_id"] != run_id]
    problems = [f"evidence ids {unknown} are not in this run's ledger"] if unknown else []

    def _matches(entry: dict[str, Any], tool: str, required: dict[str, Any]) -> bool:
        a = _as_dict(entry.get("args"))
        payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else None
        if entry.get("tool") != tool or payload is None or not entry.get("payload_kept"):
            return False
        if scope.session_date and a.get("session_date") != scope.session_date:
            return False
        if a.get("environment") not in (None, scope.environment):
            return False
        if tool == "list_intelligence" and (
            a.get("strategy_id") != scope.strategy_id or a.get("exclude_expired") != "false"
        ):
            return False
        if any(a.get(k) != v for k, v in required.items()):
            return False
        items = payload.get("items")
        return isinstance(items, list) and len(items) == 0

    for tool, required in spec.no_op_reads:
        if not any(_matches(e, tool, required) for e in own):
            problems.append(
                f"no cited zero-row read {tool}({', '.join(f'{k}={v!r}' for k, v in required.items())}) for "
                f"session_date={scope.session_date!r}, environment={scope.environment!r}"
                + (
                    ", strategy_id=" + repr(scope.strategy_id) + ", include_expired=true"
                    if tool == "list_intelligence"
                    else ""
                )
                + f" — required: {spec.describe_no_op()}"
            )
    return problems


async def _runnable_experiments(skill: str | None, run_id: str) -> list[str]:
    """``experiment:<id>`` for runnable experiments (QUEUED variant) this run created, when
    the skill counts them as its expected output (SkillSpec.experiments)."""
    from alt_agi.agent_tier.skill_outputs import spec_for  # noqa: PLC0415

    spec = spec_for(skill)
    if spec is None or not spec.experiments:
        return []
    db = get_duck()

    def _do():
        return db._db.execute(
            "SELECT experiment_id FROM experiment_lifecycle WHERE producer_run_id=? "
            "AND variant_digest IS NOT NULL ORDER BY experiment_id",
            [run_id],
        ).fetchall()

    return [f"experiment:{r[0]}" for r in await db.run_async(_do)]


async def record_no_op(run_id: str, reason: str, evidence_ids: list[str]) -> None:
    """Record a legitimate "nothing to review" outcome for the active run (MCP report_no_op)."""
    from alt_agi.agent_tier.skill_outputs import is_expected_output  # noqa: PLC0415

    run = _active
    if run is None or run.run_id != run_id:
        raise NoOpRefused("no active run")
    produced = await _produced_intelligence(run_id)
    if any(is_expected_output(run.skill, p["typed_output_type"], p["typed_output"]) for p in produced):
        raise NoOpRefused("this run already published its analysis")
    if await _runnable_experiments(run.skill, run_id):
        raise NoOpRefused("this run already created a runnable experiment")
    from alt_agi.agent_tier.skill_outputs import spec_for  # noqa: PLC0415

    spec = spec_for(run.skill)
    justification = None
    if spec is not None and spec.no_op_rule == "experiment_queue":
        from alt_agi.agent_tier.experiment_no_op import assess_experiment_no_op  # noqa: PLC0415

        problems, justification = await assess_experiment_no_op(run_id, evidence_ids)
    else:
        problems = await no_op_problems(run_id, evidence_ids)
    if problems:
        raise NoOpRefused("; ".join(problems))
    detail: dict[str, Any] = {"reason": reason[:1000], "evidence_ids": evidence_ids}
    if justification:
        detail["justification"] = justification
    await _repo().update(run_id, outcome="no_op", outcome_detail=detail)


async def _verify(run_id: str, result: agent_harness.RunResult) -> dict[str, Any]:
    from alt_agi.agent_tier.skill_outputs import is_expected_output, spec_for  # noqa: PLC0415

    produced = await _repo().produced_records(run_id)
    row = await _repo().get(run_id) or {}
    skill = row.get("skill") or (_active.skill if _active else "")
    fields: dict[str, Any] = {
        "harness_run_id": result.run_id,
        "status": result.status,
        "usage": result.usage,
        "runtime": {
            **result.runtime,
            "elapsed_seconds": result.elapsed_seconds,
            "events_seen": result.events_seen,
            "stopped": result.stopped,
            "tool_errors": result.tool_errors,
            "skill_sha256": result.skill_sha256,
        },
        "tools_called": result.tools_called,
        "skill_loaded": result.skill_loaded,
        "produced_record_ids": produced,
        "error": result.error,
        "verified": False,
        "outcome": None,
    }
    if result.status != "completed":
        return fields
    problems: list[str] = []
    try:
        status = await agent_harness.get_run_status(
            settings.AGENT_URL,
            settings.AGENT_API_KEY,
            result.run_id or "",
            runs_path=settings.AGENT_RUNS_PATH,
        )
        if status.get("status") != "completed":
            problems.append(f"gateway reports status {status.get('status')!r}")
    except Exception as exc:
        problems.append(f"gateway status check failed: {exc}")
    if not result.skill_loaded:
        problems.append("the skill was not delivered inline and skill_view was not observed")
    intel = await _produced_intelligence(run_id)
    expected = [
        p["intelligence_id"] for p in intel if is_expected_output(skill, p["typed_output_type"], p["typed_output"])
    ]
    expected += await _runnable_experiments(skill, run_id)
    spec = spec_for(skill)
    no_op = row.get("outcome") == "no_op"
    if expected:
        fields["outcome"] = "published"
        fields["runtime"]["expected_records"] = expected
    elif no_op and not produced:
        detail = _as_dict(row.get("outcome_detail"))
        np = await no_op_problems(run_id, list(detail.get("evidence_ids") or []))
        if np:
            problems.append("no-op not justified: " + "; ".join(np))
        else:
            fields["outcome"] = "no_op"
    elif not produced:
        problems.append("no records carry this producer_run_id (and no justified no-op was reported)")
    else:
        kinds = (list(spec.kinds) + list(spec.typed)) if spec else []
        problems.append(
            f"the run published only records that are not its skill's expected output {kinds}: {produced[:10]}"
        )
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
    or pre-close times (the agent never runs while the ORB strategy trades), times at or
    after SCHEDULE_RETRY_CUTOFF (they would always be missed) and duplicate skills.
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
        if skill in COPILOT_SKILLS:
            raise ValueError(f"AGENT_SCHEDULE skill {skill!r} is on-demand only (POST /v1/copilot/requests)")
        if load_skill_text(skill) is None:
            raise ValueError(f"AGENT_SCHEDULE skill {skill!r} has no skills/{skill}/SKILL.md")
        try:
            hh, mm = (int(x) for x in at.split(":"))
            t = dtime(hh, mm)
        except ValueError:
            raise ValueError(f"AGENT_SCHEDULE time {at!r} for {skill} is not HH:MM") from None
        if t < _CLOSE:
            raise ValueError(
                f"AGENT_SCHEDULE time {at} for {skill} is before the 16:00 ET close "
                "— the agent tier stays off the order path"
            )
        if t >= SCHEDULE_RETRY_CUTOFF:
            raise ValueError(
                f"AGENT_SCHEDULE time {at} for {skill} is at/after the "
                f"{SCHEDULE_RETRY_CUTOFF.strftime('%H:%M')} ET schedule cutoff — it would never run"
            )
        if any(e.skill == skill for e in entries):
            raise ValueError(f"AGENT_SCHEDULE lists {skill!r} twice")
        entries.append(ScheduleEntry(skill, t))
    return sorted(entries, key=lambda e: e.at)


def scheduled_args(skill: str, session_date: str) -> dict[str, Any]:
    args: dict[str, Any] = {
        "session_date": session_date,
        "strategy_id": settings.AGENT_SCHEDULE_STRATEGY_ID,
        "environment": settings.AGENT_SCHEDULE_ENVIRONMENT,
    }
    if skill == "session-debrief":
        # Whether the post-close import delivered EXECUTIONS / PERFORMANCE: lets the debrief
        # tell "no trades" (inputs complete, zero orders) from "inputs missing" (H1b).
        from alt_agi.agent_tier import post_close_import  # noqa: PLC0415

        args["inputs"] = post_close_import.inputs_status(session_date)
    return args


# Retry policy for scheduled slots (M1): an attempt that never reached the agent (submit
# connect error / HTTP error) or was orphaned by a restart is retried with backoff, at
# most SCHEDULE_MAX_ATTEMPTS attempts per slot, never after SCHEDULE_RETRY_CUTOFF ET.
# The same cutoff bounds FIRST attempts: a slot never attempted by then (e.g. alt-agi was
# down or redeployed in the evening) is recorded skipped("missed: after cutoff"), not run.
SCHEDULE_MAX_ATTEMPTS = 3
SCHEDULE_RETRY_BACKOFF_SECONDS = (120, 300)
SCHEDULE_RETRY_CUTOFF = dtime(20, 0)
MISSED_REASON = f"missed: after cutoff {SCHEDULE_RETRY_CUTOFF.strftime('%H:%M')} ET"
# The debrief waits for the post-close import (H1b) until the import's own wall-clock
# cutoff (post_close_import.give_up_at: close + GIVE_UP_AFTER, early-close aware) — at
# that instant the import reports ``incomplete``, so the debrief never starts while the
# import could still deliver, and never waits longer than the import tries.

_deferrals: dict[tuple[str, str], str] = {}  # (skill, session_date) -> why it has not started yet


def _as_utc(ts: Any) -> datetime | None:
    if isinstance(ts, datetime):
        return ts
    if isinstance(ts, str):
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def slot_state(attempts: list[dict[str, Any]], now_et: datetime) -> tuple[str, str | None]:
    """("open" | "taken" | "retry_wait" | "exhausted" | "missed", detail) for one scheduled
    slot. "missed" = never attempted and the cutoff has passed (record a skip, do not run)."""
    from alt_agi.storage.agent_runs import ACTIVE_STATUSES, is_retryable_attempt  # noqa: PLC0415

    if not attempts:
        if now_et.time() >= SCHEDULE_RETRY_CUTOFF:
            return "missed", MISSED_REASON
        return "open", None
    if any(a["status"] in ACTIVE_STATUSES or not is_retryable_attempt(a) for a in attempts):
        return "taken", None
    if len(attempts) >= SCHEDULE_MAX_ATTEMPTS:
        return "exhausted", f"{len(attempts)} attempts failed before reaching the agent"
    if now_et.time() >= SCHEDULE_RETRY_CUTOFF:
        return "exhausted", f"retry cutoff {SCHEDULE_RETRY_CUTOFF.strftime('%H:%M')} ET passed"
    last = attempts[-1]
    finished = _as_utc(last.get("finished_at")) or _as_utc(last.get("started_at"))
    backoff = SCHEDULE_RETRY_BACKOFF_SECONDS[min(len(attempts) - 1, len(SCHEDULE_RETRY_BACKOFF_SECONDS) - 1)]
    if finished is not None and (now_et - finished).total_seconds() < backoff:
        return "retry_wait", f"retry {len(attempts) + 1}/{SCHEDULE_MAX_ATTEMPTS} after {backoff}s backoff"
    return "open", f"retry {len(attempts) + 1}/{SCHEDULE_MAX_ATTEMPTS}: {str(last.get('error') or '')[:200]}"


async def schedule_state(now_et: datetime | None = None) -> dict[str, Any]:
    """Today's schedule with the latest attempt (if any) recorded for each entry."""
    now_et = now_et or datetime.now(_ET)
    session_date = now_et.date().isoformat()
    trading = is_trading_day(now_et)
    entries = parse_schedule()
    repo = _repo()
    items = []
    for e in entries:
        attempts = await repo.attempts_for(skill=e.skill, trigger="schedule", session_date=session_date)
        run = attempts[-1] if attempts else None
        state, detail = slot_state(attempts, now_et)
        items.append(
            {
                "skill": e.skill,
                "at_et": e.at_et,
                "due": trading and now_et.time() >= e.at,
                "run_id": run["run_id"] if run else None,
                "status": run["status"] if run else None,
                "verified": run["verified"] if run else None,
                "outcome": run.get("outcome") if run else None,
                "error": run["error"] if run else None,
                "attempts": len(attempts),
                "slot": state,
                "retry_pending": state in ("open", "retry_wait") and bool(attempts),
                "deferred": _deferrals.get((e.skill, session_date)),
                "detail": detail,
            }
        )
    from alt_agi.agent_tier import post_close_import  # noqa: PLC0415

    return {
        "session_date": session_date,
        "trading_day": trading,
        "entries": items,
        "post_close_import": post_close_import.inputs_status(session_date) if trading else None,
    }


_schedule_error_logged: str | None = None


async def _defer_for_inputs(entry: ScheduleEntry, session_date: str, now_et: datetime) -> str | None:
    """The debrief waits (bounded) for the post-close import; None = start now."""
    if entry.skill != "session-debrief":
        return None
    from alt_agi.agent_tier import post_close_import  # noqa: PLC0415

    if post_close_import.settled(session_date, now_et):
        return None
    deadline = post_close_import.give_up_at(session_date)
    if deadline is None or now_et >= deadline:
        return None  # run with args.inputs.status=incomplete — the skill states the gap
    status = post_close_import.inputs_status(session_date, now_et)
    return f"waiting for the post-close import ({status['status']}: {status['detail']})"


async def maybe_start_scheduled(now_et: datetime | None = None) -> str | None:
    """Start the next due scheduled run for today (one at a time).

    Entries run in time order; while any run is active nothing new starts, so the
    schedule is sequential. A slot is done once an attempt is active or finished in a
    way that is final; attempts that never reached the agent (or were orphaned by a
    restart / shutdown) are retried with backoff (``slot_state``). The debrief waits up
    until the post-close import's cutoff (``post_close_import.give_up_at``) without
    blocking later slots. A slot never attempted before SCHEDULE_RETRY_CUTOFF is recorded
    as skipped (missed), never started late.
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
        attempts = await repo.attempts_for(skill=entry.skill, trigger="schedule", session_date=session_date)
        state, detail = slot_state(attempts, now_et)
        if state in ("taken", "exhausted"):
            continue
        if state == "missed":
            await _record_skipped(
                entry.skill, scheduled_args(entry.skill, session_date), session_date=session_date, reason=MISSED_REASON
            )
            continue
        if state == "retry_wait":
            return None  # sequential: later entries wait for this slot's retry
        if _active is not None:
            return None  # sequential: wait for the active run to finish
        skip = await _schedule_skip_reason(entry, session_date)
        if skip:
            await _record_skipped(
                entry.skill, scheduled_args(entry.skill, session_date), session_date=session_date, reason=skip
            )
            continue
        wait = await _defer_for_inputs(entry, session_date, now_et)
        if wait:
            # The debrief waits for the post-close import, but later slots (regime-review,
            # catalyst-review) do not depend on it: they may start meanwhile. The deferred
            # slot is earlier in the order, so it is picked first once it is ready.
            _deferrals[(entry.skill, session_date)] = wait
            continue
        # Do not spend a slot attempt while the gateway is down (e.g. alt-agi restarted
        # before the Hermes pod resolves): defer until a probe succeeds. Never raises.
        from alt_agi.agent_tier import gateway  # noqa: PLC0415

        gw = await gateway.probe()
        if not gw.get("up"):
            _deferrals[(entry.skill, session_date)] = f"agent gateway down: {gw.get('error')}"
            return None
        try:
            run_id = await start_run(
                entry.skill,
                scheduled_args(entry.skill, session_date),
                trigger="schedule",
                requested_by="scheduler",
                session_date=session_date,
            )
            _deferrals.pop((entry.skill, session_date), None)
            if detail:
                logger.warning("agent_tier: scheduled %s %s", entry.skill, detail)
            return run_id
        except AgentBusy:
            return None  # retry next poll
        except AgentGatewayBusy as exc:
            _deferrals[(entry.skill, session_date)] = str(exc)
            logger.warning("agent_tier: scheduled %s deferred — %s", entry.skill, exc)
            return None
        except AgentBudgetExhausted as exc:  # raced with an on-demand run
            await _record_skipped(
                entry.skill, scheduled_args(entry.skill, session_date), session_date=session_date, reason=str(exc)
            )
        except InvalidRunArgs as exc:
            await _record_skipped(
                entry.skill,
                scheduled_args(entry.skill, session_date),
                session_date=session_date,
                reason=f"invalid scope: {exc}",
            )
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
    await _repo().create_skipped(
        run_id=run_id,
        skill=skill,
        trigger="schedule",
        args=args,
        session_date=session_date,
        requested_by="scheduler",
        reason=reason,
    )
    from alt_agi.observability import AGENT_RUNS, inc_metric  # noqa: PLC0415

    inc_metric(AGENT_RUNS, status="skipped")
    _publish(
        "agent_run_skipped",
        {"run_id": run_id, "skill": skill, "environment": args.get("environment"), "reason": reason},
    )
    logger.warning("agent_tier: scheduled %s skipped for %s — %s", skill, session_date, reason)
    return run_id


async def stop_orphans() -> int:
    """Startup: mark runs left active by a previous process ``error`` (orphaned) and ask
    the gateway to stop their harness runs (best-effort, logged)."""
    orphans = await _repo().mark_orphans()
    if orphans:
        logger.warning("agent_tier: marked %d orphaned run(s) as error", len(orphans))
    for o in orphans:
        hid = o.get("harness_run_id")
        if not hid or not settings.AGENT_URL:
            continue
        try:
            ok = await agent_harness.stop_run(
                settings.AGENT_URL, settings.AGENT_API_KEY, hid, runs_path=settings.AGENT_RUNS_PATH
            )
            logger.warning(
                "agent_tier: stop of orphaned harness run %s (agent run %s) %s",
                hid,
                o["run_id"],
                "requested" if ok else "FAILED",
            )
        except Exception as exc:
            logger.warning("agent_tier: stop of orphaned harness run %s failed: %s", hid, exc)
    return len(orphans)


async def run_scheduler() -> None:
    """Background loop (always started): gateway probe, agent metrics and — when
    AGENT_URL is set — the post-close import and schedule."""
    try:
        await stop_orphans()
    except Exception:
        logger.warning("agent_tier: orphan sweep failed", exc_info=True)
    from alt_agi.agent_tier import gateway, post_close_import  # noqa: PLC0415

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
        try:  # experiment-loop claims past their TTL → QUEUED / FAILED by attempts
            from alt_agi.storage.experiment_loop import ExperimentLoopRepo  # noqa: PLC0415

            await ExperimentLoopRepo(get_duck()).expire_claims(settings.EXPERIMENT_MAX_ATTEMPTS)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("agent_tier: experiment claim expiry failed", exc_info=True)
        try:
            await post_close_import.maybe_import()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("agent_tier: post-close import error", exc_info=True)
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
