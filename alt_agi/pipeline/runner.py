"""Autonomous pre-session pipeline runner.

Runs as a background asyncio task when PIPELINE_ENABLED=true.
Polls for CANDIDATES snapshots with no matching CandidateRanking and
executes the three-skill chain (market-regime, catalyst-research,
opportunity-ranking) deterministically — no agent in the critical path.

Design:
- Idempotent: candidate_content_digest checked before every run
- Circuit breaker: aborts if skill chain exceeds PIPELINE_MAX_RUNTIME_SECONDS
- Observable: in-memory run log (last 100 entries) accessible at /v1/pipeline/runs
- No agent on the order path: the deterministic records published here are the
  decision of record. The agent tier (alt_agi/agent_tier) runs only after the close
  (session debrief) or on demand, and writes advisory records that never supersede
  these.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, UTC
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx

from alt_agi.contracts.core import SourceType
from alt_agi.config import settings

# Environment label for PUBLIC_OBSERVATION records that are not tied to an account
PUBLIC_DATA_ENVIRONMENT = "public"
from alt_agi.market_calendar import is_trading_day, session_close_et, session_date_et
from alt_agi.pipeline.deterministic import DeterministicSkillRunner
from alt_agi.storage.duckdb_database import register_generation, complete_generation
from alt_agi.contracts.core import MARKET_WIDE_STRATEGY_ID
from alt_agi import events as event_bus
from alt_agi import observability

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")
_last_auto_import_date: str | None = None  # prevents duplicate imports per session day
_last_premarket_scan_date: str | None = None  # prevents duplicate pre-market scans per day
_last_premarket_regime_date: str | None = None  # one premarket regime per session day

_run_log: deque[dict[str, Any]] = deque(maxlen=100)

# Dedicated, bounded executor for pipeline skill execution. Provider calls that hang
# (yfinance, SEC, TradingView) occupy at most PIPELINE_EXECUTOR_WORKERS threads here and
# can never starve the default executor that API request handlers use.
_executor: ThreadPoolExecutor | None = None
_executor_lock = threading.Lock()


def get_executor() -> ThreadPoolExecutor:
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(
                max_workers=max(1, settings.PIPELINE_EXECUTOR_WORKERS),
                thread_name_prefix="pipeline",
            )
        return _executor


def shutdown_executor() -> None:
    global _executor, _halt_executor
    with _executor_lock:
        if _executor is not None:
            _executor.shutdown(wait=False, cancel_futures=True)
            _executor = None
        if _halt_executor is not None:
            _halt_executor.shutdown(wait=False, cancel_futures=True)
            _halt_executor = None


_pipeline_status: dict[str, Any] = {
    "enabled": False,
    "running": False,
    "last_check": None,
    "last_run_session": None,
    "last_run_result": None,
    "last_error": None,
    "total_runs": 0,
    "total_errors": 0,
}


def get_status() -> dict[str, Any]:
    return {**_pipeline_status, "recent_runs": list(_run_log)[-10:]}


async def _auto_import_if_needed(today: str) -> None:
    """Import CANDIDATES snapshots from alt-backend at the OR freeze window.

    Fires once per session day between 09:35–09:40 ET when BACKEND_BASE_URL is set.
    Uses BackendAdapter directly then stores via the snapshot repo — same validation
    path as POST /v1/import/backend.
    """
    global _last_auto_import_date
    if _last_auto_import_date == today:
        return  # already imported for this session date

    if not is_trading_day(today):
        return  # weekend / NYSE holiday — alt-backend has no session to export

    if not settings.BACKEND_BASE_URL:
        logger.debug("pipeline: auto-import skipped — BACKEND_BASE_URL not configured")
        return

    now_et = datetime.now(_ET)
    window_start = now_et.replace(hour=9, minute=35, second=0, microsecond=0)
    # Window extended to 10:00 ET (was 09:40) to cover OR freeze delays.
    # Alt-backend freezes OR at 09:35 ET but _wait_until drift or slow bar fetches
    # can delay freeze by up to 25 minutes. The pipeline must still get candidates.
    window_end = now_et.replace(hour=10, minute=0, second=0, microsecond=0)
    if not (window_start <= now_et <= window_end):
        return  # outside OR freeze window

    logger.info("pipeline: auto-import triggered session=%s", today)
    try:
        from alt_agi.adapters.backend import BackendAdapter, BackendUnavailableError  # noqa: F401
        from alt_agi.api.snapshots import _validate_snapshot, _repo as _snap_repo
        from alt_agi.storage.duckdb_database import get_duck
        from alt_agi.storage.duckdb_repositories import ConflictError

        adapter = BackendAdapter()
        snapshots = await adapter.import_snapshots(snapshot_type="CANDIDATES", session_date=today)
        if not snapshots:
            logger.warning("pipeline: auto-import returned no CANDIDATES snapshots session=%s", today)
            return

        from alt_agi.services.provenance import pipeline_principal_name  # noqa: PLC0415

        producer = pipeline_principal_name()
        repo = _snap_repo()
        imported = 0
        for snap in snapshots:
            snap_id = snap.get("snapshot_id")
            if not snap_id:
                continue
            errors = _validate_snapshot(snap)
            if errors:
                logger.warning("pipeline: auto-import snapshot %s failed validation: %s", snap_id, errors)
                continue
            context = snap.get("context", {})
            row = {
                "snapshot_id": snap_id,
                "snapshot_type": snap.get("snapshot_type", ""),
                "installation_id": context.get("installation_id", ""),
                "environment": context.get("environment", ""),
                "account_ref": context.get("account_ref", ""),
                "strategy_id": context.get("strategy_id", ""),
                "strategy_version": context.get("strategy_version", ""),
                "config_digest": context.get("config_digest", ""),
                "session_id": context.get("session_id"),
                "session_date": context.get("session_date"),
                "data_feed": context.get("data_feed", ""),
                "source_type": context.get("source_type", ""),
                "quality": snap.get("quality", "PARTIAL"),
                "content_digest": snap.get("content_digest", ""),
                "observed_at": snap.get("observed_at", ""),
                "available_at": snap.get("available_at", ""),
                "payload": snap.get("payload", {}),
                "limitations": snap.get("limitations", []),
                "source_ref": snap.get("source_ref", "backend"),
                "produced_by": producer,
            }
            try:
                result = await repo.insert(row)
                if result == "created":
                    imported += 1
            except ConflictError:
                pass  # already exists — idempotent
            except Exception as exc:
                logger.warning("pipeline: auto-import insert failed snap=%s: %s", snap_id, exc)

        if imported > 0:
            await get_duck().checkpoint()
            logger.info("pipeline: auto-import complete imported=%d session=%s", imported, today)
            # Only mark done when we actually imported something — if validation
            # failed for all snapshots on a transient error, allow retry next poll.
            _last_auto_import_date = today

    except Exception as exc:
        logger.warning("pipeline: auto-import failed (non-critical): %s", exc)
        # Do not set _last_auto_import_date — allow retry on next poll cycle


async def _run_premarket_scan_if_needed(today: str, base: str, token: str) -> None:
    """Run pre-market gap scan at 08:00–09:28 ET and publish PremktScanResult intelligence.

    Fires once per session day. Finds the top 200 gap movers from TradingView
    before the market opens, so alt-backend can build a catalyst-first ORB universe
    instead of using ADV top-30. Falls back gracefully if TradingView is unavailable.
    """
    global _last_premarket_scan_date
    now_et = datetime.now(_ET)
    if not is_trading_day(now_et):
        return  # weekend or NYSE holiday — no session
    window_start = now_et.replace(hour=8, minute=0, second=0, microsecond=0)
    late_start = now_et.replace(hour=9, minute=15, second=0, microsecond=0)
    window_end = now_et.replace(hour=9, minute=28, second=0, microsecond=0)
    if not (window_start <= now_et <= window_end):
        return  # outside pre-market scan window
    # Two slots: an early scan (08:00–09:14) and a late refresh (09:15–09:28) that
    # supersedes it with post-08:30 premarket data for the worker's ~09:25 freeze.
    slot = "late" if now_et >= late_start else "early"
    slot_key = f"{today}:{slot}"
    if _last_premarket_scan_date in (slot_key, f"{today}:late"):
        return  # this slot (or the late refresh) already done today

    # Quick idempotency check via API — avoid re-running if another process already published
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(
                f"{base}/v1/intelligence",
                params={
                    "typed_output_type": "PremktScanResult",
                    "strategy_id": MARKET_WIDE_STRATEGY_ID,
                    "environment": PUBLIC_DATA_ENVIRONMENT,  # same context the scan is written under
                    "session_date": today,
                    "exclude_expired": "true",
                    "limit": "1",
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            items = r.json().get("items") if r.status_code == 200 else None
            if items:
                from alt_agi.adapters.tradingview_screener import scan_filters_look_broken  # noqa: PLC0415

                prev = items[0]
                prev_candidates = (prev.get("typed_output") or {}).get("candidates", [])
                prev_min_price = float((prev.get("metrics") or {}).get("min_price") or 5.0)
                prev_slot = (prev.get("metrics") or {}).get("scan_slot", "early")
                if (
                    prev.get("status") == "COMPLETE"
                    and not scan_filters_look_broken(
                        prev_candidates,
                        min_price=prev_min_price,
                    )
                    and (slot == "early" or prev_slot == "late")
                ):
                    _last_premarket_scan_date = f"{today}:{prev_slot}"
                    logger.debug("pipeline: premarket-scan already published session=%s", today)
                    return
                # Existing record fails the quality gate — fall through; the
                # runner supersedes it with a fresh scan.
    except Exception:
        pass  # network error — proceed and let the runner's idempotency check handle it

    logger.info("pipeline: running premarket-scan session=%s", today)
    try:
        # Public market data has no trading environment (settings.ENVIRONMENT is the
        # *service* deployment mode) and no strategy: the scan is market-wide.
        ctx = _public_ctx(today)
        runner = DeterministicSkillRunner(
            base_url=base,
            token=token,
            strategy_context=ctx,
            session_date=today,
            timeout=30.0,
        )
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            get_executor(),
            functools.partial(runner.run_premarket_scan, refresh=(slot == "late")),
        )
        if isinstance(result, Exception):
            raise result
        _last_premarket_scan_date = slot_key
        observability.mark_job_success("premarket_scan")
        logger.info(
            "pipeline: premarket-scan complete session=%s created=%s intelligence_id=%s",
            today,
            result.get("created", True),
            result.get("intelligence_id") or (result.get("existing") or {}).get("intelligence_id"),
        )
    except Exception as exc:
        observability.mark_job_failure("premarket_scan")
        logger.warning("pipeline: premarket-scan failed (non-critical): %s", exc)
        # Do NOT set _last_premarket_scan_date — allow retry on next poll cycle


def _public_ctx(today: str) -> dict[str, Any]:
    return {
        "installation_id": settings.PIPELINE_INSTALLATION_ID,
        "environment": PUBLIC_DATA_ENVIRONMENT,
        "account_ref": "",
        "strategy_id": MARKET_WIDE_STRATEGY_ID,  # market-wide public record, strategy-neutral
        "strategy_version": "1.1.0",
        "config_digest": "",
        "session_date": today,
        "data_feed": "public",
        "source_type": SourceType.PUBLIC_OBSERVATION.value,
    }


# Minimum spacing between premarket regime attempts while the record is not COMPLETE
# (provider outage). Retries are bounded by the 08:00–09:28 ET window.
PREMARKET_REGIME_RETRY_SECONDS = 120.0
_last_premarket_regime_attempt: float | None = None  # time.monotonic() of the last attempt


async def _run_premarket_regime_if_needed(today: str, base: str, token: str) -> None:
    """Publish the market regime before the open (08:00–09:28 ET).

    The ORB worker reads the regime at session start (~08:55 ET); producing it only
    after the 09:35 candidate snapshot meant the worker never saw it. The 09:35
    pipeline run refreshes this record with the opening gap (superseding it).

    The day is marked done only once a COMPLETE regime exists. An INSUFFICIENT_DATA
    record (Yahoo flaky at 08:00) is retried every PREMARKET_REGIME_RETRY_SECONDS
    until 09:28 and superseded (``<id>-r<ts>``) as soon as data returns.
    """
    global _last_premarket_regime_date, _last_premarket_regime_attempt
    if _last_premarket_regime_date == today:
        return
    now_et = datetime.now(_ET)
    if not is_trading_day(now_et):
        return
    if not (
        now_et.replace(hour=8, minute=0, second=0, microsecond=0)
        <= now_et
        <= now_et.replace(hour=9, minute=28, second=0, microsecond=0)
    ):
        return
    mono = time.monotonic()
    if (
        _last_premarket_regime_attempt is not None
        and mono - _last_premarket_regime_attempt < PREMARKET_REGIME_RETRY_SECONDS
    ):
        return
    _last_premarket_regime_attempt = mono
    try:
        runner = DeterministicSkillRunner(
            base_url=base,
            token=token,
            strategy_context=_public_ctx(today),
            session_date=today,
            timeout=30.0,
        )
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(get_executor(), runner.run_market_regime)
        # created=False is either {"existing": prev} (record already there) or the
        # read-back record itself (idempotent replay) — both carry the status.
        record = result.get("existing") or result
        status = (record or {}).get("status")
        if status == "COMPLETE":
            _last_premarket_regime_date = today
            observability.mark_job_success("premarket_regime")
        else:
            observability.mark_job_failure("premarket_regime")
        logger.info(
            "pipeline: premarket market-regime session=%s created=%s status=%s%s",
            today,
            result.get("created", True),
            status,
            "" if status == "COMPLETE" else " (retrying until 09:28 ET)",
        )
    except Exception as exc:
        observability.mark_job_failure("premarket_regime")
        logger.warning("pipeline: premarket market-regime failed (retry next poll): %s", exc)


_last_event_calendar_key: str | None = None  # "<date>:early" / "<date>:late"


async def _run_event_calendar_if_needed(today: str, base: str, token: str) -> None:
    """Publish the EventCalendar premarket (08:00–09:28 ET, deadline 09:00).

    Early slot waits for the premarket scan (so scan symbols get earnings timing)
    but publishes regardless from 08:45 to meet the 09:00 deadline. The late slot
    (09:15+) refreshes it only if the late re-scan added symbols.
    """
    global _last_event_calendar_key
    now_et = datetime.now(_ET)
    if not is_trading_day(now_et):
        return
    start = now_et.replace(hour=8, minute=0, second=0, microsecond=0)
    end = now_et.replace(hour=9, minute=28, second=0, microsecond=0)
    if not (start <= now_et <= end):
        return
    slot = "late" if now_et >= now_et.replace(hour=9, minute=15, second=0, microsecond=0) else "early"
    if _last_event_calendar_key in (f"{today}:{slot}", f"{today}:late"):
        return
    scan_ready = _last_premarket_scan_date is not None and _last_premarket_scan_date.startswith(today)
    if slot == "early" and not scan_ready and now_et < now_et.replace(hour=8, minute=45, second=0, microsecond=0):
        return
    try:
        runner = DeterministicSkillRunner(
            base_url=base,
            token=token,
            strategy_context=_public_ctx(today),
            session_date=today,
            timeout=30.0,
        )
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            get_executor(),
            functools.partial(runner.run_event_calendar, refresh=(slot == "late")),
        )
        if result.get("status") == "COMPLETE" or (result.get("existing") or {}).get("status") == "COMPLETE":
            _last_event_calendar_key = f"{today}:{slot}"  # INSUFFICIENT_DATA → retry next poll
        observability.mark_job_success("event_calendar")
        logger.info("pipeline: event-calendar session=%s slot=%s created=%s", today, slot, result.get("created", True))
    except Exception as exc:
        observability.mark_job_failure("event_calendar")
        logger.warning("pipeline: event-calendar failed (retry next poll): %s", exc)


async def _run_eligibility_if_needed(today: str, base: str, token: str) -> None:
    """Publish EligibilityAssessment after the late re-scan (09:15–09:28 ET).

    Idempotent on the scan record id, so calling every poll in the window only
    publishes when a new (superseding) scan appears. From 09:30 ET to the close the
    regular-session halt re-check runs instead: it is spawned in the background
    (``_run_eligibility_halt_refresh_if_needed``) so it never delays this poll.
    """
    await _run_eligibility_halt_refresh_if_needed(today, base, token)
    now_et = datetime.now(_ET)
    if not is_trading_day(now_et):
        return
    if not (
        now_et.replace(hour=9, minute=15, second=0, microsecond=0)
        <= now_et
        <= now_et.replace(hour=9, minute=28, second=0, microsecond=0)
    ):
        return
    try:
        runner = DeterministicSkillRunner(
            base_url=base,
            token=token,
            strategy_context=_public_ctx(today),
            session_date=today,
            timeout=30.0,
        )
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(get_executor(), runner.run_eligibility)
        if result.get("skipped"):
            return
        observability.mark_job_success("eligibility")
        if result.get("created") is not False:
            logger.info("pipeline: eligibility published session=%s status=%s", today, result.get("status"))
    except Exception as exc:
        observability.mark_job_failure("eligibility")
        logger.warning("pipeline: eligibility failed (retry next poll): %s", exc)


ELIGIBILITY_HALT_REFRESH_MINUTES = 5
_last_eligibility_halt_slot: str | None = None  # "<date>:<HH:MM>" of the last 5-min slot run
HALT_REFRESH_TIMEOUT_SECONDS = 240  # < the 5-min halt slot
_halt_refresh_task: asyncio.Task | None = None  # in-flight background re-check, if any
# Own single thread: the re-check never takes a worker from the CANDIDATES chain's pool.
_halt_executor: ThreadPoolExecutor | None = None


def _abandon_halt_executor() -> None:
    """Drop the (possibly hung) single-thread halts executor; the next slot gets a fresh one."""
    global _halt_executor
    with _executor_lock:
        stale, _halt_executor = _halt_executor, None
    if stale is not None:
        stale.shutdown(wait=False, cancel_futures=True)


def _get_halt_executor() -> ThreadPoolExecutor:
    global _halt_executor
    with _executor_lock:
        if _halt_executor is None:
            _halt_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pipeline-halts")
        return _halt_executor


def _halt_refresh_slot(today: str) -> str | None:
    """The current 5-min regular-session slot key, or None outside 09:30 → close (ET)."""
    now_et = datetime.now(_ET)
    if not is_trading_day(now_et):
        return None
    close_et = session_close_et(now_et.date())
    if close_et is None:
        return None
    if not (now_et.replace(hour=9, minute=30, second=0, microsecond=0) <= now_et < close_et):
        return None
    minute = now_et.minute - now_et.minute % ELIGIBILITY_HALT_REFRESH_MINUTES
    return f"{today}:{now_et.hour:02d}:{minute:02d}"


async def _run_eligibility_halt_refresh_if_needed(today: str, base: str, token: str) -> None:
    """Regular-session halt re-check: every 5 min from 09:30 ET to the (early-aware) close.

    The worker re-reads eligibility every 5 min after its freeze and can lift a HALTED
    symbol on a newer record, so intraday halts / resumptions must be republished.
    ``run_eligibility_halt_refresh`` supersedes the record only when a symbol's
    halt_status changed — no churn otherwise. The halts feed is cached (60 s).

    Never awaited inline: the work is spawned as a background task on its own
    one-thread executor, so a slow halts feed (LULD halts cluster 09:30–09:45) can
    never delay the 09:35 CANDIDATES → ranking chain in the same poll. At most one
    re-check is in flight; the slot is marked done only when it succeeds.
    """
    global _halt_refresh_task
    slot = _halt_refresh_slot(today)
    if slot is None or _last_eligibility_halt_slot == slot:
        return
    if _halt_refresh_task is not None and not _halt_refresh_task.done():
        return
    _halt_refresh_task = event_bus.spawn(_eligibility_halt_refresh_job(today, base, token, slot))


async def _eligibility_halt_refresh_job(today: str, base: str, token: str, slot: str) -> None:
    global _last_eligibility_halt_slot
    try:
        runner = DeterministicSkillRunner(
            base_url=base,
            token=token,
            strategy_context=_public_ctx(today),
            session_date=today,
            timeout=30.0,
        )
        loop = asyncio.get_running_loop()
        # Bounded under the 5-min slot: a hung feed must not block every later slot.
        result = await asyncio.wait_for(
            loop.run_in_executor(_get_halt_executor(), runner.run_eligibility_halt_refresh),
            timeout=HALT_REFRESH_TIMEOUT_SECONDS,
        )
        _last_eligibility_halt_slot = slot
        observability.mark_job_success("eligibility_halt_refresh")
        if result.get("created") is True:
            logger.info(
                "pipeline: eligibility republished (halt change) session=%s changes=%s",
                today,
                result.get("halt_changes"),
            )
    except TimeoutError:
        _abandon_halt_executor()  # the hung thread can't be killed; don't queue behind it
        observability.mark_job_failure("eligibility_halt_refresh")
        logger.warning(
            "pipeline: eligibility halt refresh timed out after %ss (retry next slot)", HALT_REFRESH_TIMEOUT_SECONDS
        )
    except Exception as exc:
        observability.mark_job_failure("eligibility_halt_refresh")
        logger.warning("pipeline: eligibility halt refresh failed (retry next poll): %s", exc)


async def run_forever() -> None:
    """Main background loop — runs until cancelled by lifespan shutdown."""
    _pipeline_status["enabled"] = True
    logger.info(
        "pipeline: runner started poll_interval=%ds max_runtime=%ds",
        settings.PIPELINE_POLL_INTERVAL_SECONDS,
        settings.PIPELINE_MAX_RUNTIME_SECONDS,
    )
    while True:
        try:
            await _poll_and_run()
        except asyncio.CancelledError:
            logger.info("pipeline: runner cancelled — shutting down cleanly")
            _pipeline_status["enabled"] = False
            raise
        except Exception as exc:
            _pipeline_status["last_error"] = str(exc)
            _pipeline_status["total_errors"] += 1
            logger.error("pipeline: unhandled error in poll loop: %s", exc, exc_info=True)

        await asyncio.sleep(settings.PIPELINE_POLL_INTERVAL_SECONDS)


# CANDIDATES snapshots are account-scoped (PAPER_ACTUAL / LIVE_ACTUAL), and
# GET /v1/snapshots only returns them when the matching environment is requested.
# Only the configured environments are polled (ALT_AGI_PIPELINE_ENVIRONMENTS, default
# paper): the deployed pipeline principal is restricted to its environments, so
# polling any other one is a guaranteed 403 every poll.


async def _list_candidate_snapshots(base: str, headers: dict[str, str], session_date: str) -> list[dict]:
    """CANDIDATES snapshots for a session across the configured environments (fixtures excluded)."""
    snapshots: list[dict] = []
    seen: set[str] = set()
    async with httpx.AsyncClient(timeout=15) as client:
        for env in settings.pipeline_environments:
            resp = await client.get(
                f"{base}/v1/snapshots",
                params={
                    "snapshot_type": "CANDIDATES",
                    "session_date": session_date,
                    "environment": env,
                    "limit": "10",
                    # producer filter in SQL (before limit): untrusted rows cannot
                    # crowd trusted ones out of the page
                    "trusted_candidate_producers": "true",
                },
                headers=headers,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"snapshots list returned HTTP {resp.status_code}")
            for snap in resp.json().get("items", []):
                # PUBLIC_OBSERVATION snapshots appear under every environment — keep once
                if snap.get("snapshot_id") not in seen:
                    seen.add(snap.get("snapshot_id"))
                    snapshots.append(snap)
    return await _trusted_candidates(snapshots)


async def _trusted_candidates(snapshots: list[dict]) -> list[dict]:
    """Drop CANDIDATES snapshots not written by a configured candidate producer.

    The CandidateRanking drives the worker's sizing, so only alt-agi's own backend import
    (pipeline principal), admin imports and CANDIDATE_SNAPSHOT_PRODUCERS are ranked — a
    leaked write token cannot inject a watchlist. Pre-migration-17 rows (produced_by NULL,
    recorded before the column appeared) are accepted as legacy."""
    from alt_agi.services.provenance import candidate_snapshot_producers, candidate_snapshot_trusted  # noqa: PLC0415
    from alt_agi.storage.duckdb_database import SNAPSHOT_PRODUCED_BY_SINCE_KEY, get_duck  # noqa: PLC0415

    if not snapshots:
        return snapshots
    try:
        cutoff = await get_duck().get_metadata(SNAPSHOT_PRODUCED_BY_SINCE_KEY)
    except Exception:
        cutoff = None
    producers = candidate_snapshot_producers()
    trusted = []
    for snap in snapshots:
        if candidate_snapshot_trusted(snap, producers=producers, legacy_cutoff=cutoff):
            trusted.append(snap)
        else:
            logger.warning(
                "pipeline: ignoring CANDIDATES snapshot %s from untrusted producer %r "
                "(not in ALT_AGI_CANDIDATE_SNAPSHOT_PRODUCERS)",
                snap.get("snapshot_id"),
                snap.get("produced_by"),
            )
    return trusted


# Consecutive poll-failure counters per kind. The first failure and every
# POLL_FAILURE_WARN_EVERY-th consecutive one are logged at WARNING (a broken pipeline
# token must be visible), the rest at DEBUG. A success resets the counter.
POLL_FAILURE_WARN_EVERY = 20
_poll_failures: dict[str, int] = {}


def _warn_throttled(kind: str, msg: str, *args: Any) -> None:
    n = _poll_failures.get(kind, 0) + 1
    _poll_failures[kind] = n
    if n == 1 or n % POLL_FAILURE_WARN_EVERY == 0:
        logger.warning(msg + " (consecutive failures: %d)", *args, n)
    else:
        logger.debug(msg, *args)


_counters_session: str | None = None  # ET session date the failure counters belong to

# Jobs whose consecutive-failure gauges are reset at each ET session boundary.
SESSION_SCOPED_JOBS = (
    "snapshot_chain",
    "premarket_scan",
    "premarket_regime",
    "event_calendar",
    "eligibility",
    "eligibility_halt_refresh",
)


def _roll_session(today: str) -> None:
    """Reset per-session failure state when the ET session date changes.

    A bad evening (or any failure streak) must never carry into the next premarket:
    throttled poll-failure counters and the per-job consecutive-failure gauges start
    from zero each session. (altagi_pipeline_consecutive_errors only counts runs of
    the current session — see observability._StateCollector._pipeline.)"""
    global _counters_session
    if _counters_session == today:
        return
    if _counters_session is not None:
        logger.info("pipeline: new session %s — resetting failure counters (previous %s)", today, _counters_session)
        _poll_failures.clear()
        for job in SESSION_SCOPED_JOBS:
            observability.reset_job_failures(job)
    _counters_session = today


def _chain_window_open(today: str, now: datetime | None = None) -> bool:
    """The automatic CANDIDATES → ranking chain runs only before the session close.

    A ranking computed after the close is useless to the worker and would be built
    from after-hours prices; manual triggers (POST /v1/pipeline/trigger) bypass this."""
    close = session_close_et(today)
    if close is None:
        return False
    current = now if now is not None else datetime.now(UTC)
    return current < close


async def _poll_and_run(*, manual: bool = False) -> None:
    """Check for unprocessed CANDIDATES snapshots and trigger the skill chain."""
    _pipeline_status["last_check"] = datetime.now(UTC).isoformat()

    # Session dates are US/Eastern trading days, never UTC dates.
    today = session_date_et()
    _roll_session(today)
    if not is_trading_day(today):
        logger.debug("pipeline: %s is not an NYSE trading day — skipping poll", today)
        return
    base = settings.API_URL
    token = settings.pipeline_token
    headers = {"Authorization": f"Bearer {token}"}

    await _auto_import_if_needed(today)
    await _run_premarket_scan_if_needed(today, base, token)
    await _run_premarket_regime_if_needed(today, base, token)
    await _run_event_calendar_if_needed(today, base, token)
    await _run_eligibility_if_needed(today, base, token)

    if not manual and not _chain_window_open(today):
        logger.debug("pipeline: session %s closed — snapshot chain not run automatically", today)
        return

    try:
        snapshots = await _list_candidate_snapshots(base, headers, today)
    except Exception as exc:
        _warn_throttled(
            "snapshot-list",
            "pipeline: failed to list CANDIDATES snapshots (check ALT_AGI_PIPELINE_API_TOKEN scope/validity): %s",
            exc,
        )
        return
    _poll_failures.pop("snapshot-list", None)

    if not snapshots:
        logger.debug("pipeline: no CANDIDATES snapshots for session=%s", today)
        return

    for snap in snapshots:
        snap_id = snap.get("snapshot_id", "")
        try:
            if await _ranking_exists(snap, base, headers, today):
                continue
        except Exception as exc:
            _warn_throttled("ranking-check", "pipeline: ranking check failed for snap=%s: %s", snap_id, exc)
            continue
        _poll_failures.pop("ranking-check", None)
        try:
            await _run_pipeline_for_snapshot(snap, base, token, today)
        except Exception as exc:  # _run_pipeline_for_snapshot records its own errors
            logger.error("pipeline: skill chain crashed snap=%s: %s", snap_id, exc, exc_info=True)


async def _ranking_exists(snap: dict[str, Any], base: str, headers: dict[str, str], session_date: str) -> bool:
    """True when a CandidateRanking for this CANDIDATES snapshot is already stored.

    Derived from the database (survives restarts) and deliberately includes EXPIRED
    rankings: the ranking expires at 16:30 ET, and checking only unexpired records made
    every evening poll re-run the chain for the morning's snapshot — whose
    content-addressed ranking id then 409'd against the stored record on every poll.
    A snapshot counts as ranked when a ranking cites its snapshot id or its digest.
    """
    snap_id = snap.get("snapshot_id", "")
    content_digest = snap.get("content_digest", "")
    snap_ctx = snap.get("context") or {}
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(
            f"{base}/v1/intelligence",
            params={
                "typed_output_type": "CandidateRanking",
                "strategy_id": snap_ctx.get("strategy_id", ""),
                "environment": snap_ctx.get("environment", settings.ENVIRONMENT),
                "session_date": session_date,
                "exclude_expired": "false",
                "limit": "200",
            },
            headers=headers,
        )
    if r.status_code != 200:
        raise RuntimeError(f"intelligence list returned HTTP {r.status_code}")
    items = r.json().get("items", [])
    if len(items) >= 200:
        logger.warning(
            "pipeline: ranking lookup returned 200 records for session=%s — list may be "
            "truncated; the processed check could miss an older ranking",
            session_date,
        )
    for rec in items:
        if _ranking_cites_snapshot(rec, snap_id, content_digest):
            logger.debug("pipeline: ranking exists snap=%s digest=%s", snap_id, content_digest[:12])
            return True
    return False


def _ranking_cites_snapshot(rec: dict[str, Any], snap_id: str, content_digest: str) -> bool:
    to = rec.get("typed_output") or {}
    if snap_id and (to.get("candidate_snapshot_id") == snap_id or snap_id in (rec.get("input_snapshot_ids") or [])):
        return True
    return bool(content_digest) and to.get("candidate_content_digest") == content_digest


async def _run_pipeline_for_snapshot(
    snap: dict[str, Any],
    base: str,
    token: str,
    session_date: str,
) -> None:
    """Execute market-regime + catalyst-research (parallel) → opportunity-ranking."""
    snap_id = snap.get("snapshot_id", "unknown")
    context = snap.get("context", {})
    strategy_id = context.get("strategy_id", "unknown")
    # Every SSE event about this (account-scoped) snapshot carries its scope, so
    # /v1/session/stream can drop it for principals restricted to other environments.
    scope = {"environment": context.get("environment"), "source_type": context.get("source_type")}

    _pipeline_status["running"] = True
    start = time.monotonic()
    run_entry: dict[str, Any] = {
        "session_date": session_date,
        "snapshot_id": snap_id,
        "strategy_id": strategy_id,
        "started_at": datetime.now(UTC).isoformat(),
        "status": "running",
        "steps": {},
    }
    _run_log.append(run_entry)
    _pipeline_status["total_runs"] += 1

    logger.info(
        "pipeline: starting skill chain snap=%s strategy=%s session=%s",
        snap_id,
        strategy_id,
        session_date,
    )
    # Bind pipeline context so every log line within this run carries it
    try:
        import structlog as _sl

        _sl.contextvars.bind_contextvars(
            snap_id=snap_id[:8] if snap_id else "?",
            session_date=session_date,
            strategy_id=strategy_id,
        )
    except Exception:
        pass

    # Steps 1+2 use public context — market-regime and catalyst-research consume
    # Yahoo Finance / SEC EDGAR data, so PUBLIC_OBSERVATION is semantically correct.
    public_ctx = {
        **context,
        "installation_id": settings.PIPELINE_INSTALLATION_ID,
        "source_type": SourceType.PUBLIC_OBSERVATION.value,
    }
    # Step 3 uses paper context — CandidateRanking is derived from PAPER_ACTUAL candidates;
    # preserve source_type from the snapshot rather than overriding it.
    paper_ctx = {
        **context,
        "installation_id": settings.PIPELINE_INSTALLATION_ID,
        # source_type intentionally NOT overridden — stays PAPER_ACTUAL from snapshot
    }

    skill_timeout = min(settings.PIPELINE_MAX_RUNTIME_SECONDS / 3, 25.0)

    nemotron = None
    if settings.PIPELINE_NEMOTRON_URL:
        from alt_agi.adapters.nemotron_decision import NemotronDecisionAdapter  # noqa: PLC0415

        nemotron = NemotronDecisionAdapter(
            base_url=settings.PIPELINE_NEMOTRON_URL,
            timeout=min(skill_timeout, 10.0),
        )
        logger.info("pipeline: Nemotron Decision adapter configured url=%s", settings.PIPELINE_NEMOTRON_URL)

    # Hard deadline shared by every skill in this run: once it passes, the runners
    # refuse to publish (see DeterministicSkillRunner._post), so a result computed by a
    # thread that outlived the circuit breaker is discarded instead of written.
    deadline = start + settings.PIPELINE_MAX_RUNTIME_SECONDS
    runner = DeterministicSkillRunner(
        base_url=base,
        token=token,
        strategy_context=public_ctx,
        session_date=session_date,
        timeout=skill_timeout,
        nemotron=nemotron,
        nemotron_confidence_threshold=settings.PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD,
        deadline=deadline,
    )
    runner_paper = DeterministicSkillRunner(
        base_url=base,
        token=token,
        strategy_context=paper_ctx,
        session_date=session_date,
        timeout=skill_timeout,
        nemotron=nemotron,
        nemotron_confidence_threshold=settings.PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD,
        deadline=deadline,
    )

    payload = snap.get("payload", {})
    candidates = payload.get("candidates", [])
    symbols = [c["symbol"] for c in candidates if c.get("static_eligible", True)]

    if not symbols:
        logger.warning("pipeline: no eligible symbols in snap=%s", snap_id)
        run_entry["status"] = "skipped"
        run_entry["reason"] = "no_eligible_symbols"
        _pipeline_status["running"] = False
        return

    def _check_circuit_breaker() -> None:
        elapsed = time.monotonic() - start
        if elapsed > settings.PIPELINE_MAX_RUNTIME_SECONDS:
            raise TimeoutError(
                f"Pipeline exceeded {settings.PIPELINE_MAX_RUNTIME_SECONDS}s circuit breaker (elapsed {elapsed:.1f}s)"
            )

    try:
        loop = asyncio.get_running_loop()

        # Steps 1+2: register generation then run in parallel
        register_generation(
            strategy_id,
            session_date,
            "MarketRegimeAssessment",
            producer=settings.PIPELINE_INSTALLATION_ID,
            snapshot_id=snap_id,
        )
        register_generation(
            strategy_id,
            session_date,
            "CatalystAssessment",
            producer=settings.PIPELINE_INSTALLATION_ID,
            snapshot_id=snap_id,
        )

        try:
            event_bus.publish_nowait(
                "pipeline_started",
                {**scope, "snapshot_id": snap_id, "symbol_count": len(symbols)},
                strategy_id=strategy_id,
            )
            event_bus.publish_nowait(
                "pipeline_step_started",
                {**scope, "step": "market-regime", "snapshot_id": snap_id},
                strategy_id=strategy_id,
            )
            event_bus.publish_nowait(
                "pipeline_step_started",
                {**scope, "step": "catalyst-research", "snapshot_id": snap_id, "symbol_count": len(symbols)},
                strategy_id=strategy_id,
            )
        except Exception:
            pass  # event publish failure must never affect the pipeline

        pool = get_executor()
        regime_fut = loop.run_in_executor(pool, runner.run_market_regime)
        catalyst_fut = loop.run_in_executor(pool, runner.run_catalyst_research, symbols)
        # Bounded by the overall deadline: on timeout the threads may keep running, but
        # the shared deadline makes them refuse to publish, and we stop waiting here.
        try:
            regime_result, catalyst_result = await asyncio.wait_for(
                asyncio.gather(regime_fut, catalyst_fut, return_exceptions=True),
                timeout=max(deadline - time.monotonic(), 0.1),
            )
        except TimeoutError:
            runner.cancel()
            raise TimeoutError(
                f"Pipeline exceeded {settings.PIPELINE_MAX_RUNTIME_SECONDS}s circuit breaker "
                "during market-regime/catalyst-research"
            ) from None

        complete_generation(strategy_id, session_date, "MarketRegimeAssessment")
        complete_generation(strategy_id, session_date, "CatalystAssessment")

        _check_circuit_breaker()

        # Notify UI of parallel step completions
        try:
            event_bus.publish_nowait(
                "pipeline_step_complete",
                {
                    **scope,
                    "step": "market-regime",
                    "snapshot_id": snap_id,
                    "status": "error" if isinstance(regime_result, Exception) else "ok",
                },
                strategy_id=strategy_id,
            )
            event_bus.publish_nowait(
                "pipeline_step_complete",
                {
                    **scope,
                    "step": "catalyst-research",
                    "snapshot_id": snap_id,
                    "status": "error" if isinstance(catalyst_result, Exception) else "ok",
                },
                strategy_id=strategy_id,
            )
            event_bus.publish_nowait(
                "pipeline_step_started",
                {**scope, "step": "opportunity-ranking", "snapshot_id": snap_id},
                strategy_id=strategy_id,
            )
        except Exception:
            pass

        # Unpack regime
        regime_record: dict[str, Any] | None = None
        if isinstance(regime_result, Exception):
            logger.warning("pipeline: market-regime failed: %s", regime_result)
            run_entry["steps"]["market_regime"] = {"status": "error", "error": str(regime_result)}
        else:
            regime_ok = cast("dict[str, Any]", regime_result)  # gather result: not an Exception
            created = regime_ok.get("created")
            run_entry["steps"]["market_regime"] = {"status": "ok", "created": created}
            regime_record = regime_ok.get("existing") if created is False else regime_ok

        # Unpack catalyst
        catalyst_record: dict[str, Any] | None = None
        if isinstance(catalyst_result, Exception):
            logger.warning("pipeline: catalyst-research failed: %s", catalyst_result)
            run_entry["steps"]["catalyst_research"] = {"status": "error", "error": str(catalyst_result)}
        else:
            catalyst_ok = cast("dict[str, Any]", catalyst_result)  # gather result: not an Exception
            created = catalyst_ok.get("created")
            run_entry["steps"]["catalyst_research"] = {"status": "ok", "created": created}
            catalyst_record = catalyst_ok.get("existing") if created is False else catalyst_ok

        upstream_errors = {
            key: run_entry["steps"][key]["error"]
            for key in ("market_regime", "catalyst_research")
            if run_entry["steps"].get(key, {}).get("status") == "error"
        }

        # Step 3: ranking — bounded by remaining budget so yfinance calls can't hang the pipeline
        _check_circuit_breaker()
        register_generation(
            strategy_id,
            session_date,
            "CandidateRanking",
            producer=settings.PIPELINE_INSTALLATION_ID,
            snapshot_id=snap_id,
        )
        ranking_timeout = max(deadline - time.monotonic(), 0.1)
        try:
            ranking_result = await asyncio.wait_for(
                loop.run_in_executor(
                    pool,
                    functools.partial(
                        runner_paper.run_opportunity_ranking,
                        snap,
                        regime_record,
                        catalyst_record,
                        upstream_errors=upstream_errors,
                    ),
                ),
                timeout=ranking_timeout,
            )
        except TimeoutError:
            runner_paper.cancel()
            raise TimeoutError(
                f"Pipeline exceeded {settings.PIPELINE_MAX_RUNTIME_SECONDS}s circuit breaker during opportunity-ranking"
            ) from None
        complete_generation(strategy_id, session_date, "CandidateRanking")

        if isinstance(ranking_result, Exception):
            raise ranking_result

        created = ranking_result.get("created")
        completeness = (
            (ranking_result.get("typed_output") or {}).get("completeness") if created is not False else "existing"
        )
        degraded_inputs = list(ranking_result.get("degraded_inputs") or [])
        run_entry["steps"]["opportunity_ranking"] = {
            "status": "degraded" if degraded_inputs else "ok",
            "created": created,
            "completeness": completeness,
            **({"degraded_inputs": degraded_inputs} if degraded_inputs else {}),
        }

        # An upstream failure (regime / catalysts) means the ranking was published
        # without those inputs: the run is "degraded", not "complete".
        degraded = bool(upstream_errors or degraded_inputs)
        elapsed = time.monotonic() - start
        run_entry["status"] = "degraded" if degraded else "complete"
        run_entry["elapsed_seconds"] = round(elapsed, 1)
        run_entry["completed_at"] = datetime.now(UTC).isoformat()
        _pipeline_status["last_run_session"] = session_date
        _pipeline_status["last_run_result"] = run_entry["status"]
        if upstream_errors:
            observability.mark_job_failure("snapshot_chain")
            logger.warning(
                "pipeline: skill chain DEGRADED snap=%s upstream failures=%s", snap_id, sorted(upstream_errors)
            )
        else:
            observability.mark_job_success("snapshot_chain")

        logger.info(
            "pipeline: skill chain complete snap=%s elapsed=%.1fs regime=%s catalyst=%s ranking=%s",
            snap_id,
            elapsed,
            run_entry["steps"].get("market_regime", {}).get("status"),
            run_entry["steps"].get("catalyst_research", {}).get("status"),
            run_entry["steps"].get("opportunity_ranking", {}).get("status"),
        )

        try:
            event_bus.publish_nowait(
                "pipeline_step_complete",
                {
                    **scope,
                    "step": "opportunity-ranking",
                    "snapshot_id": snap_id,
                    "status": run_entry["steps"].get("opportunity_ranking", {}).get("status"),
                    "completeness": run_entry["steps"].get("opportunity_ranking", {}).get("completeness"),
                },
                strategy_id=strategy_id,
            )
            event_bus.publish_nowait(
                "pipeline_complete",
                {
                    **scope,
                    "snapshot_id": snap_id,
                    "session_date": session_date,
                    "elapsed_seconds": round(elapsed, 1),
                    "steps": run_entry["steps"],
                },
                strategy_id=strategy_id,
            )
        except Exception:
            pass

    except (TimeoutError, Exception) as exc:
        observability.mark_job_failure("snapshot_chain")
        # Always clear generation registry on any failure path
        complete_generation(strategy_id, session_date, "MarketRegimeAssessment")
        complete_generation(strategy_id, session_date, "CatalystAssessment")
        complete_generation(strategy_id, session_date, "CandidateRanking")
        elapsed = time.monotonic() - start
        try:
            event_bus.publish_nowait(
                "pipeline_error",
                {**scope, "snapshot_id": snap_id, "error": str(exc), "elapsed_seconds": round(elapsed, 1)},
                strategy_id=strategy_id,
            )
        except Exception:
            pass
        if isinstance(exc, TimeoutError):
            run_entry.update({"status": "timeout", "elapsed_seconds": round(elapsed, 1), "error": str(exc)})
            _pipeline_status["last_run_result"] = "timeout"
            _pipeline_status["total_errors"] += 1
            logger.error("pipeline: CIRCUIT BREAKER triggered snap=%s elapsed=%.1fs", snap_id, elapsed)
        else:
            run_entry.update({"status": "error", "elapsed_seconds": round(elapsed, 1), "error": str(exc)})
            _pipeline_status["last_run_result"] = "error"
            _pipeline_status["last_error"] = str(exc)
            _pipeline_status["total_errors"] += 1
            logger.error("pipeline: skill chain error snap=%s: %s", snap_id, exc, exc_info=True)
    finally:
        _pipeline_status["running"] = False


async def trigger_now(session_date: str | None = None) -> dict[str, Any]:
    """Manually trigger the pipeline — called by POST /v1/pipeline/trigger."""
    # Manual trigger is explicit operator intent, so it is allowed on any date;
    # the default is today's US/Eastern session date.
    today = session_date or session_date_et()
    base = settings.API_URL
    token = settings.pipeline_token
    headers = {"Authorization": f"Bearer {token}"}

    try:
        snapshots = await _list_candidate_snapshots(base, headers, today)
    except Exception as exc:
        return {"triggered": False, "reason": f"snapshots list failed: {exc}"}

    if not snapshots:
        return {
            "triggered": False,
            "reason": f"no CANDIDATES snapshots for session={today}",
        }

    event_bus.spawn(_poll_and_run(manual=True))
    return {
        "triggered": True,
        "session_date": today,
        "snapshots_found": len(snapshots),
        "message": "Pipeline triggered — check /v1/pipeline/status for progress",
    }
