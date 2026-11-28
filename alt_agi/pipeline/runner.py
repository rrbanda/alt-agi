"""Autonomous pre-session pipeline runner.

Runs as a background asyncio task when PIPELINE_ENABLED=true.
Polls for CANDIDATES snapshots with no matching CandidateRanking and
executes the three-skill chain (market-regime, catalyst-research,
opportunity-ranking) deterministically — no LLM in the critical path.

Design:
- Idempotent: candidate_content_digest checked before every run
- Circuit breaker: aborts if skill chain exceeds PIPELINE_MAX_RUNTIME_SECONDS
- Observable: in-memory run log (last 100 entries) accessible at /v1/pipeline/runs
- Hermes enhancement: if PIPELINE_HERMES_URL is set, fires a non-blocking
  request after the deterministic run so LLM analysis can supersede the records
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

import httpx

from alt_agi.config import settings
from alt_agi.pipeline.deterministic import DeterministicSkillRunner
from alt_agi.storage.duckdb_database import register_generation, complete_generation
from alt_agi import events as event_bus

logger = logging.getLogger(__name__)

_run_log: deque[dict[str, Any]] = deque(maxlen=100)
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


async def _poll_and_run() -> None:
    """Check for unprocessed CANDIDATES snapshots and trigger the skill chain."""
    _pipeline_status["last_check"] = datetime.now(timezone.utc).isoformat()

    base = settings.API_URL
    token = settings.API_TOKEN
    headers = {"Authorization": f"Bearer {token}"}
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                f"{base}/v1/snapshots",
                params={"snapshot_type": "CANDIDATES", "session_date": today, "limit": "10"},
                headers=headers,
            )
            if resp.status_code != 200:
                logger.debug("pipeline: snapshots list returned %d", resp.status_code)
                return
            snapshots = resp.json().get("items", [])
    except Exception as exc:
        logger.debug("pipeline: failed to fetch snapshots: %s", exc)
        return

    if not snapshots:
        logger.debug("pipeline: no CANDIDATES snapshots for session=%s", today)
        return

    for snap in snapshots:
        snap_id = snap.get("snapshot_id", "")
        content_digest = snap.get("content_digest", "")
        strategy_id = (snap.get("context") or {}).get("strategy_id", "")

        # Check if ranking already exists for this exact digest
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.get(
                    f"{base}/v1/intelligence",
                    params={
                        "typed_output_type": "CandidateRanking",
                        "strategy_id": strategy_id,
                        "session_date": today,
                        "exclude_expired": "true",
                        "limit": "5",
                    },
                    headers=headers,
                )
                if r.status_code == 200:
                    for rec in r.json().get("items", []):
                        ranked_digest = (rec.get("typed_output") or {}).get(
                            "candidate_content_digest", ""
                        )
                        if ranked_digest == content_digest:
                            logger.debug(
                                "pipeline: ranking exists snap=%s digest=%s",
                                snap_id, content_digest[:12],
                            )
                            break
                    else:
                        await _run_pipeline_for_snapshot(snap, base, token, today)
        except Exception as exc:
            logger.debug("pipeline: check failed for snap=%s: %s", snap_id, exc)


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

    _pipeline_status["running"] = True
    start = time.monotonic()
    run_entry: dict[str, Any] = {
        "session_date": session_date,
        "snapshot_id": snap_id,
        "strategy_id": strategy_id,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "status": "running",
        "steps": {},
    }
    _run_log.append(run_entry)
    _pipeline_status["total_runs"] += 1

    logger.info(
        "pipeline: starting skill chain snap=%s strategy=%s session=%s",
        snap_id, strategy_id, session_date,
    )

    # Pipeline publishes intelligence as PUBLIC_OBSERVATION (uses Yahoo Finance + SEC EDGAR)
    pipeline_ctx = {
        **context,
        "installation_id": settings.PIPELINE_INSTALLATION_ID,
        "source_type": "PUBLIC_OBSERVATION",
    }

    skill_timeout = min(settings.PIPELINE_MAX_RUNTIME_SECONDS / 3, 25.0)
    runner = DeterministicSkillRunner(
        base_url=base,
        token=token,
        strategy_context=pipeline_ctx,
        session_date=session_date,
        timeout=skill_timeout,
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
                f"Pipeline exceeded {settings.PIPELINE_MAX_RUNTIME_SECONDS}s circuit breaker "
                f"(elapsed {elapsed:.1f}s)"
            )

    try:
        loop = asyncio.get_running_loop()

        # Steps 1+2: register generation then run in parallel
        register_generation(strategy_id, session_date, "MarketRegimeAssessment",
                            producer=settings.PIPELINE_INSTALLATION_ID, snapshot_id=snap_id)
        register_generation(strategy_id, session_date, "CatalystAssessment",
                            producer=settings.PIPELINE_INSTALLATION_ID, snapshot_id=snap_id)

        try:
            asyncio.create_task(event_bus.publish(
                "pipeline_started",
                {"snapshot_id": snap_id, "symbol_count": len(symbols)},
                strategy_id=strategy_id,
            ))
            asyncio.create_task(event_bus.publish(
                "pipeline_step_started",
                {"step": "market-regime", "snapshot_id": snap_id},
                strategy_id=strategy_id,
            ))
            asyncio.create_task(event_bus.publish(
                "pipeline_step_started",
                {"step": "catalyst-research", "snapshot_id": snap_id, "symbol_count": len(symbols)},
                strategy_id=strategy_id,
            ))
        except Exception:
            pass  # event publish failure must never affect the pipeline

        regime_fut = loop.run_in_executor(None, runner.run_market_regime)
        catalyst_fut = loop.run_in_executor(None, runner.run_catalyst_research, symbols)
        regime_result, catalyst_result = await asyncio.gather(
            regime_fut, catalyst_fut, return_exceptions=True
        )

        complete_generation(strategy_id, session_date, "MarketRegimeAssessment")
        complete_generation(strategy_id, session_date, "CatalystAssessment")

        _check_circuit_breaker()

        # Notify UI of parallel step completions
        try:
            asyncio.create_task(event_bus.publish(
                "pipeline_step_complete",
                {"step": "market-regime", "snapshot_id": snap_id,
                 "status": "error" if isinstance(regime_result, Exception) else "ok"},
                strategy_id=strategy_id,
            ))
            asyncio.create_task(event_bus.publish(
                "pipeline_step_complete",
                {"step": "catalyst-research", "snapshot_id": snap_id,
                 "status": "error" if isinstance(catalyst_result, Exception) else "ok"},
                strategy_id=strategy_id,
            ))
            asyncio.create_task(event_bus.publish(
                "pipeline_step_started",
                {"step": "opportunity-ranking", "snapshot_id": snap_id},
                strategy_id=strategy_id,
            ))
        except Exception:
            pass

        # Unpack regime
        regime_record: dict[str, Any] | None = None
        if isinstance(regime_result, Exception):
            logger.warning("pipeline: market-regime failed: %s", regime_result)
            run_entry["steps"]["market_regime"] = {"status": "error", "error": str(regime_result)}
        else:
            created = regime_result.get("created")
            run_entry["steps"]["market_regime"] = {"status": "ok", "created": created}
            regime_record = (
                regime_result.get("existing")
                if created is False
                else regime_result
            )

        # Unpack catalyst
        catalyst_record: dict[str, Any] | None = None
        if isinstance(catalyst_result, Exception):
            logger.warning("pipeline: catalyst-research failed: %s", catalyst_result)
            run_entry["steps"]["catalyst_research"] = {
                "status": "error", "error": str(catalyst_result)
            }
        else:
            created = catalyst_result.get("created")
            run_entry["steps"]["catalyst_research"] = {"status": "ok", "created": created}
            catalyst_record = (
                catalyst_result.get("existing")
                if created is False
                else catalyst_result
            )

        # Step 3: ranking
        _check_circuit_breaker()
        register_generation(strategy_id, session_date, "CandidateRanking",
                            producer=settings.PIPELINE_INSTALLATION_ID, snapshot_id=snap_id)
        ranking_result = await loop.run_in_executor(
            None, runner.run_opportunity_ranking, snap, regime_record, catalyst_record
        )
        complete_generation(strategy_id, session_date, "CandidateRanking")

        if isinstance(ranking_result, Exception):
            raise ranking_result

        created = ranking_result.get("created")
        completeness = (
            (ranking_result.get("typed_output") or {}).get("completeness")
            if created is not False
            else "existing"
        )
        run_entry["steps"]["opportunity_ranking"] = {
            "status": "ok",
            "created": created,
            "completeness": completeness,
        }

        elapsed = time.monotonic() - start
        run_entry["status"] = "complete"
        run_entry["elapsed_seconds"] = round(elapsed, 1)
        run_entry["completed_at"] = datetime.now(timezone.utc).isoformat()
        _pipeline_status["last_run_session"] = session_date
        _pipeline_status["last_run_result"] = "complete"

        logger.info(
            "pipeline: skill chain complete snap=%s elapsed=%.1fs "
            "regime=%s catalyst=%s ranking=%s",
            snap_id, elapsed,
            run_entry["steps"].get("market_regime", {}).get("status"),
            run_entry["steps"].get("catalyst_research", {}).get("status"),
            run_entry["steps"].get("opportunity_ranking", {}).get("status"),
        )

        try:
            asyncio.create_task(event_bus.publish(
                "pipeline_step_complete",
                {"step": "opportunity-ranking", "snapshot_id": snap_id,
                 "status": run_entry["steps"].get("opportunity_ranking", {}).get("status"),
                 "completeness": run_entry["steps"].get("opportunity_ranking", {}).get("completeness")},
                strategy_id=strategy_id,
            ))
            asyncio.create_task(event_bus.publish(
                "pipeline_complete",
                {"snapshot_id": snap_id, "session_date": session_date,
                 "elapsed_seconds": round(elapsed, 1), "steps": run_entry["steps"]},
                strategy_id=strategy_id,
            ))
        except Exception:
            pass

        # Optional: fire Hermes LLM enhancement — non-blocking, best-effort
        if settings.PIPELINE_HERMES_URL:
            asyncio.create_task(
                _trigger_hermes_enhancement(snap_id, session_date, strategy_id)
            )

    except (TimeoutError, Exception) as exc:
        # Always clear generation registry on any failure path
        complete_generation(strategy_id, session_date, "MarketRegimeAssessment")
        complete_generation(strategy_id, session_date, "CatalystAssessment")
        complete_generation(strategy_id, session_date, "CandidateRanking")
        elapsed = time.monotonic() - start
        try:
            asyncio.create_task(event_bus.publish(
                "pipeline_error",
                {"snapshot_id": snap_id, "error": str(exc), "elapsed_seconds": round(elapsed, 1)},
                strategy_id=strategy_id,
            ))
        except Exception:
            pass
        if isinstance(exc, TimeoutError):
            run_entry.update({"status": "timeout", "elapsed_seconds": round(elapsed, 1), "error": str(exc)})
            _pipeline_status["last_run_result"] = "timeout"
            _pipeline_status["total_errors"] += 1
            logger.error(
                "pipeline: CIRCUIT BREAKER triggered snap=%s elapsed=%.1fs", snap_id, elapsed
            )
        else:
            run_entry.update({"status": "error", "elapsed_seconds": round(elapsed, 1), "error": str(exc)})
            _pipeline_status["last_run_result"] = "error"
            _pipeline_status["last_error"] = str(exc)
            _pipeline_status["total_errors"] += 1
            logger.error("pipeline: skill chain error snap=%s: %s", snap_id, exc, exc_info=True)
    finally:
        _pipeline_status["running"] = False


async def _trigger_hermes_enhancement(
    snap_id: str, session_date: str, strategy_id: str
) -> None:
    """Fire-and-forget Hermes enhancement request.

    Hermes runs the full skill chain with LLM reasoning and supersedes the
    deterministic records. Called only after the gate already has a valid
    CandidateRanking, so this never blocks the critical path.
    """
    hermes_url = settings.PIPELINE_HERMES_URL
    hermes_key = settings.PIPELINE_HERMES_API_KEY
    if not hermes_url:
        return

    prompt = (
        f"Session {session_date}: CANDIDATES snapshot {snap_id} for strategy {strategy_id} "
        f"has been processed deterministically by the pipeline runner. Run the full skill "
        f"chain (market-regime, catalyst-research, opportunity-ranking) with LLM reasoning "
        f"to supersede the deterministic intelligence records. "
        f"Use supersedes_id to link your records to the existing deterministic ones."
    )
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(
                f"{hermes_url.rstrip('/')}/v1/chat/completions",
                json={"model": "hermes", "messages": [{"role": "user", "content": prompt}]},
                headers={"Authorization": f"Bearer {hermes_key}"},
            )
        logger.info("pipeline: Hermes enhancement triggered session=%s", session_date)
    except Exception as exc:
        logger.debug("pipeline: Hermes enhancement trigger failed (non-critical): %s", exc)


async def trigger_now(session_date: str | None = None) -> dict[str, Any]:
    """Manually trigger the pipeline — called by POST /v1/pipeline/trigger."""
    today = session_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    base = settings.API_URL
    token = settings.API_TOKEN
    headers = {"Authorization": f"Bearer {token}"}

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                f"{base}/v1/snapshots",
                params={"snapshot_type": "CANDIDATES", "session_date": today, "limit": "10"},
                headers=headers,
            )
            if resp.status_code != 200:
                return {
                    "triggered": False,
                    "reason": f"snapshots list returned HTTP {resp.status_code}",
                }
            snapshots = resp.json().get("items", [])
    except Exception as exc:
        return {"triggered": False, "reason": f"snapshots list failed: {exc}"}

    if not snapshots:
        return {
            "triggered": False,
            "reason": f"no CANDIDATES snapshots for session={today}",
        }

    asyncio.create_task(_poll_and_run())
    return {
        "triggered": True,
        "session_date": today,
        "snapshots_found": len(snapshots),
        "message": "Pipeline triggered — check /v1/pipeline/status for progress",
    }
