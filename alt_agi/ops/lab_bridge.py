"""Strategy Lab run-now (spec 0020): research and reports start when there is work.

When an idea is saved or refined, alt-agi asks Hermes to run @analyst's research job now, in the
``analyst`` profile (public token). When research lands, a spec is approved, a build is registered or a
trial step finishes, it runs @quant's report job now, in the ``quant`` profile. Both go through Hermes'
jobs API (``POST /p/<profile>/api/jobs/<id>/run``), the same API ``hermes-cron-sync`` uses, with
``ALT_AGI_AGENT_URL`` and ``ALT_AGI_AGENT_API_KEY``. Each run labels itself by its minute
(cron-jobs.yaml), so a run-now never collides with the day's scheduled run.

At most one run-now per idea and state, and ``DAILY_CAP`` per ET day. Fire-and-forget: a failure is
logged and counted, and never blocks or fails the write. Off when the agent URL or key is unset. The
scheduled slots stay as the safety net.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from alt_agi.config import settings
from alt_agi.market_calendar import is_trading_day
from alt_agi.runtime import get_runtime

logger = logging.getLogger(__name__)

RESEARCH = ("analyst", "altagi-strategy-research-am")
REPORT = ("quant", "altagi-strategy-report-am")
DAILY_CAP = 40
_TIMEOUT = 10.0
_HTTP_OK_BELOW = 300
_ET = ZoneInfo("America/New_York")

Transport = Callable[[], httpx.AsyncBaseTransport | None]


@dataclass
class LabBridgeState:
    day: str = ""
    fired: set[str] = field(default_factory=set)
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    outcomes: list[tuple[str, str, str]] = field(default_factory=list)  # (key, job, outcome), for tests/ops
    transport: httpx.AsyncBaseTransport | None = None


def state() -> LabBridgeState:
    return get_runtime().slot(LabBridgeState)


def _enabled() -> bool:
    return bool(settings.AGENT_URL) and bool(settings.AGENT_API_KEY.get_secret_value())


def _admit(key: str, now: datetime | None = None) -> bool:
    st = state()
    day = (now or datetime.now(_ET)).astimezone(_ET).date().isoformat()
    if st.day != day:
        st.day, st.fired = day, set()
    if key in st.fired or len(st.fired) >= DAILY_CAP:
        return False
    st.fired.add(key)
    return True


async def _run_now(profile: str, job: str, key: str) -> None:
    st = state()
    base = str(settings.AGENT_URL).rstrip("/")
    headers = {"Authorization": f"Bearer {settings.AGENT_API_KEY.get_secret_value()}"}
    outcome = "failed"
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, headers=headers, transport=st.transport) as client:
            listed = await client.get(f"{base}/p/{profile}/api/jobs")
            listed.raise_for_status()
            body = listed.json()
            jobs = body.get("jobs", body) if isinstance(body, dict) else body
            job_id = next((str(j["id"]) for j in jobs if j.get("name") == job), None)
            if job_id is None:
                outcome = "no-job"
            else:
                resp = await client.post(f"{base}/p/{profile}/api/jobs/{job_id}/run")
                outcome = "sent" if resp.status_code < _HTTP_OK_BELOW else f"http{resp.status_code}"
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("lab bridge: run-now %s/%s for %s failed: %s", profile, job, key, exc)
    if outcome != "sent":
        logger.warning("lab bridge: run-now %s/%s for %s: %s", profile, job, key, outcome)
    st.outcomes.append((key, job, outcome))


def _fire(target: tuple[str, str], key: str, now: datetime | None = None) -> bool:
    """Schedule one run-now (never raises, never blocks); False when off, not a trading day (the lab runs
    begin only on trading days: the next trading day's first slot catches up), deduplicated or capped."""
    try:
        loop = asyncio.get_running_loop()
        today = (now or datetime.now(_ET)).astimezone(_ET).date()
        if not _enabled() or not is_trading_day(today) or not _admit(key, now):
            return False
        profile, job = target
        task = loop.create_task(_run_now(profile, job, key))
        st = state()
        st.tasks.add(task)
        task.add_done_callback(st.tasks.discard)
    except RuntimeError:  # no running loop (sync caller): the scheduled slot catches up
        return False
    else:
        return True


def research(idea_id: str, state_name: str) -> bool:
    """An idea was saved or refined: run @analyst's research now."""
    return _fire(RESEARCH, f"research:{idea_id}:{state_name}")


def report(idea_id: str, state_name: str) -> bool:
    """The idea reached a reportable state: run @quant's report now."""
    return _fire(REPORT, f"report:{idea_id}:{state_name}")


async def drain() -> None:
    """Wait for in-flight run-now tasks (tests and shutdown)."""
    tasks = list(state().tasks)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
