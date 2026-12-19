"""Agent run execution: one run through the gateway (submit, follow, verify, record),
token accounting, run events, and stopping harness runs alt-agi no longer tracks (stray
runs before a start, orphans after a restart)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi import events as event_bus
from alt_agi.adapters import agent_harness
from alt_agi.agent_tier import learning
from alt_agi.agent_tier.catalog import require_skill_text
from alt_agi.agent_tier.verification import _verify
from alt_agi.config import settings
from alt_agi.services.agent_runs import agent_tier_state as state
from alt_agi.storage.agent_runs import AgentRunRepo, run_tokens
from alt_agi.storage.duckdb_database import get_duck
import contextlib

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")


def _repo() -> AgentRunRepo:
    return AgentRunRepo(get_duck())


async def gateway_stray_run() -> str | None:
    """A harness run alt-agi started earlier (recent, not completed normally) that the
    gateway still reports active, or None. Best-effort: a status call that fails does
    not block (the gateway may be down; the run itself will then fail to submit).

    Limitation: the Hermes API has no "list runs" endpoint, so runs started on the
    gateway by anyone else are not visible here (see docs: the hermes token is for
    alt-agi-started runs only)."""
    st = state()
    since = datetime.now(_ET) - timedelta(seconds=max(3600.0, 2 * settings.AGENT_RUN_TIMEOUT_SECONDS))
    for row in await _repo().recent_unconfirmed(since):
        hid = row["harness_run_id"]
        if hid in st.confirmed_idle:
            continue
        try:
            gw_run = await agent_harness.get_run_status(
                settings.AGENT_URL, settings.AGENT_API_KEY.get_secret_value(), hid, runs_path=settings.AGENT_RUNS_PATH
            )
        except Exception:
            continue
        status = str(gw_run.get("status") or "")
        if status in agent_harness.ACTIVE_GATEWAY_STATUSES:
            await agent_harness.stop_run(
                settings.AGENT_URL, settings.AGENT_API_KEY.get_secret_value(), hid, runs_path=settings.AGENT_RUNS_PATH
            )
            return (
                f"gateway still reports harness run {hid} (agent run {row['run_id']}) as {status!r}; "
                "stop requested — not starting another run until it ends"
            )
        st.confirmed_idle.add(hid)
    return None


async def _execute(run_id: str, skill: str, args: dict[str, Any], *, timeout: float | None = None) -> None:
    st = state()
    repo = _repo()

    submitted = False

    async def _submitted(harness_run_id: str) -> None:
        nonlocal submitted
        submitted = True
        # Persist the gateway's run id immediately: a crash from here on still leaves a
        # stoppable id for the orphan sweep (H3).
        await repo.update(run_id, harness_run_id=harness_run_id)

    lessons: list[dict[str, Any]] = []
    try:
        skill_text = require_skill_text(skill)  # never start a run without the reviewed procedure
        lessons = await learning.lessons_for_run()
        lessons_text = learning.render_lessons(lessons)
        await learning.record_delivery(lessons, run_id, skill)  # before submit: exposure reads it
        await repo.update(run_id, status="running")
        _publish("agent_run_started", {"run_id": run_id, "skill": skill, "environment": args.get("environment")})
        result = await agent_harness.run_skill(
            settings.AGENT_URL,
            settings.AGENT_API_KEY.get_secret_value(),
            skill,
            {**args, "alt_agi_run_id": run_id},
            session_ref=run_id,
            model=settings.AGENT_MODEL or None,
            total_timeout=timeout or settings.AGENT_RUN_TIMEOUT_SECONDS,
            runs_path=settings.AGENT_RUNS_PATH,
            skill_text=skill_text,
            lessons_text=lessons_text,
            on_submitted=_submitted,
        )
        fields = await _verify(run_id, result)
        if lessons and submitted:
            fields.setdefault("runtime", {}).update(
                lessons=[x["lesson_id"] for x in lessons],
                lessons_sha256=hashlib.sha256(lessons_text.encode()).hexdigest(),
            )
    except asyncio.CancelledError:
        # Graceful shutdown: the harness has already asked the gateway to stop the run.
        # Recorded like an orphan (status error + "shutdown:") so the scheduled slot is
        # retried after the restart instead of being lost for the day.
        st.active = None
        await _record_shutdown(repo, run_id)
        raise
    except Exception as exc:  # never let a run crash the loop
        logger.error("agent_tier: run %s crashed: %s", run_id, exc, exc_info=True)
        fields = {"status": "error", "error": f"internal: {exc}", "verified": False}
    finally:
        st.active = None  # writes after this point are refused (run no longer active)
        if lessons and not submitted:  # never reached the gateway: it received nothing
            lessons = []
            await asyncio.shield(learning.cancel_delivery(run_id))  # also during a shutdown
    await _record_finished(repo, run_id, skill, args, fields)
    if lessons:
        await learning.evaluate_lessons([x["lesson_id"] for x in lessons])


async def _record_shutdown(repo: AgentRunRepo, run_id: str) -> None:
    """Best effort, shielded from the cancellation in progress: store the run as ended by
    shutdown, with the records it produced so far."""
    from alt_agi.storage.agent_runs import SHUTDOWN_PREFIX  # noqa: PLC0415

    try:
        produced = await asyncio.shield(repo.produced_records(run_id))
    except BaseException:
        produced = []
    with contextlib.suppress(BaseException):
        await asyncio.shield(
            repo.finish(
                run_id,
                status="error",
                verified=False,
                produced_record_ids=produced,
                error=f"{SHUTDOWN_PREFIX} alt-agi shut down while the run was active (gateway run stop requested)",
            )
        )


async def _record_finished(
    repo: AgentRunRepo, run_id: str, skill: str, args: dict[str, Any], fields: dict[str, Any]
) -> None:
    """Store the verified result, count it and announce it (SSE + log)."""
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
    """Record the run's token usage (as reported by the gateway) in runtime and metrics.
    Reported only — there is no token budget or per-run cap."""
    from alt_agi.observability import AGENT_TOKENS, inc_metric  # noqa: PLC0415

    tokens = run_tokens(fields.get("usage"))
    runtime = fields.get("runtime")
    if not isinstance(runtime, dict):
        runtime = fields["runtime"] = {}
    runtime["tokens"] = tokens
    if tokens:
        inc_metric(AGENT_TOKENS, tokens)
        logger.info("agent_tier: run %s (%s) used %d tokens", run_id, skill, tokens)


def _publish(event: str, payload: dict[str, Any]) -> None:
    with contextlib.suppress(Exception):
        event_bus.publish_nowait(event, payload, strategy_id=settings.AGENT_SCHEDULE_STRATEGY_ID)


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
                settings.AGENT_URL, settings.AGENT_API_KEY.get_secret_value(), hid, runs_path=settings.AGENT_RUNS_PATH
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
