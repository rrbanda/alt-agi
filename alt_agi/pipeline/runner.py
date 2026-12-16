"""Autonomous pre-session pipeline runner.

Runs as a background asyncio task when PIPELINE_ENABLED=true.
Polls for CANDIDATES snapshots with no matching CandidateRanking and
executes the three-skill chain (market-regime, catalyst-research,
opportunity-ranking) deterministically — no LLM in the critical path.

Design:
- Idempotent: candidate_content_digest checked before every run
- Circuit breaker: aborts if skill chain exceeds PIPELINE_MAX_RUNTIME_SECONDS
- Observable: in-memory run log (last 100 entries) accessible at /v1/pipeline/runs
- LLM enhancement: if ALT_AGI_LLM_API_URL is set, fires a non-blocking
  async task after the deterministic run; fetches market data, sends structured
  prompts with typed output schemas, parses JSON responses, and publishes new
  intelligence records superseding the deterministic ones via the REST API.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from alt_agi.adapters.llm_provider import resolve_llm_config, call_llm
from alt_agi.config import settings
from alt_agi.pipeline.deterministic import DeterministicSkillRunner
from alt_agi.storage.duckdb_database import register_generation, complete_generation
from alt_agi import events as event_bus

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")
_last_auto_import_date: str | None = None      # prevents duplicate imports per session day
_last_premarket_scan_date: str | None = None   # prevents duplicate pre-market scans per day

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


async def _auto_import_if_needed(today: str) -> None:
    """Import CANDIDATES snapshots from alt-backend at the OR freeze window.

    Fires once per session day between 09:35–09:40 ET when BACKEND_BASE_URL is set.
    Uses BackendAdapter directly then stores via the snapshot repo — same validation
    path as POST /v1/import/backend.
    """
    global _last_auto_import_date
    if _last_auto_import_date == today:
        return  # already imported for this session date

    if not settings.BACKEND_BASE_URL:
        logger.debug("pipeline: auto-import skipped — BACKEND_BASE_URL not configured")
        return

    now_et = datetime.now(_ET)
    window_start = now_et.replace(hour=9, minute=35, second=0, microsecond=0)
    # Window extended to 10:00 ET (was 09:40) to cover OR freeze delays.
    # Alt-backend freezes OR at 09:35 ET but _wait_until drift or slow bar fetches
    # can delay freeze by up to 25 minutes. The pipeline must still get candidates.
    window_end   = now_et.replace(hour=10, minute=0, second=0, microsecond=0)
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
    if _last_premarket_scan_date == today:
        return  # already scanned today

    now_et = datetime.now(_ET)
    window_start = now_et.replace(hour=8,  minute=0,  second=0, microsecond=0)
    window_end   = now_et.replace(hour=9,  minute=28, second=0, microsecond=0)
    if not (window_start <= now_et <= window_end):
        return  # outside pre-market scan window

    # Quick idempotency check via API — avoid re-running if another process already published
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(
                f"{base}/v1/intelligence",
                params={
                    "typed_output_type": "PremktScanResult",
                    "session_date": today,
                    "exclude_expired": "true",
                    "limit": "1",
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            if r.status_code == 200 and r.json().get("items"):
                _last_premarket_scan_date = today
                logger.debug("pipeline: premarket-scan already published session=%s", today)
                return
    except Exception:
        pass  # network error — proceed and let the runner's idempotency check handle it

    logger.info("pipeline: running premarket-scan session=%s", today)
    try:
        ctx = {
            "installation_id": settings.PIPELINE_INSTALLATION_ID,
            "environment": settings.ENVIRONMENT,
            "account_ref": "",
            "strategy_id": "ALT-ORB-01",
            "strategy_version": "1.1.0",
            "config_digest": "",
            "session_date": today,
            "data_feed": "public",
            "source_type": "PUBLIC_OBSERVATION",
        }
        runner = DeterministicSkillRunner(
            base_url=base,
            token=token,
            strategy_context=ctx,
            session_date=today,
            timeout=30.0,
        )
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, runner.run_premarket_scan)
        if isinstance(result, Exception):
            raise result
        _last_premarket_scan_date = today
        candidates = (result.get("typed_output") or {}).get("candidates", [])
        logger.info(
            "pipeline: premarket-scan complete session=%s candidates=%d",
            today, len(candidates),
        )
    except Exception as exc:
        logger.warning("pipeline: premarket-scan failed (non-critical): %s", exc)
        # Do NOT set _last_premarket_scan_date — allow retry on next poll cycle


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

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    base = settings.API_URL
    token = settings.API_TOKEN
    headers = {"Authorization": f"Bearer {token}"}

    await _auto_import_if_needed(today)
    await _run_premarket_scan_if_needed(today, base, token)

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
        "source_type": "PUBLIC_OBSERVATION",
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

    runner = DeterministicSkillRunner(
        base_url=base,
        token=token,
        strategy_context=public_ctx,
        session_date=session_date,
        timeout=skill_timeout,
        nemotron=nemotron,
        nemotron_confidence_threshold=settings.PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD,
    )
    runner_paper = DeterministicSkillRunner(
        base_url=base,
        token=token,
        strategy_context=paper_ctx,
        session_date=session_date,
        timeout=skill_timeout,
        nemotron=nemotron,
        nemotron_confidence_threshold=settings.PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD,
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

        # Step 3: ranking — bounded by remaining budget so yfinance calls can't hang the pipeline
        _check_circuit_breaker()
        register_generation(strategy_id, session_date, "CandidateRanking",
                            producer=settings.PIPELINE_INSTALLATION_ID, snapshot_id=snap_id)
        remaining_budget = settings.PIPELINE_MAX_RUNTIME_SECONDS - (time.monotonic() - start)
        ranking_timeout = max(remaining_budget - 2.0, 25.0)  # at least 25s regardless of budget
        ranking_result = await asyncio.wait_for(
            loop.run_in_executor(
                None, runner_paper.run_opportunity_ranking, snap, regime_record, catalyst_record
            ),
            timeout=ranking_timeout,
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

        # Optional: fire LLM enhancement — non-blocking, best-effort
        # resolve_llm_config checks ALT_AGI_LLM_API_URL / ALT_AGI_LLM_PROVIDER correctly
        _llm_base, _, _ = resolve_llm_config(settings)
        if _llm_base:
            asyncio.create_task(
                _trigger_llm_enhancement(
                    snap_id, session_date, strategy_id, candidates, base,
                    public_ctx=public_ctx, paper_ctx=paper_ctx,
                )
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


# ── Structured system prompts for LLM enhancement ────────────────────────────
# Each prompt instructs the LLM to respond with ONLY a JSON object conforming
# to the typed output schema. No prose, no markdown code blocks.

_MARKET_REGIME_SYSTEM_PROMPT = """\
You are a quantitative market analyst. Analyze the provided market data and return \
ONLY a JSON object — no prose, no markdown, no explanation.

Required JSON schema (all fields required):
{
  "direction": "<BULLISH|BEARISH|NEUTRAL|UNKNOWN>",
  "structure": "<TRENDING|RANGING|UNKNOWN>",
  "volatility": "<LOW|NORMAL|HIGH|UNKNOWN>",
  "methodology_id": "llm-market-regime-v1",
  "methodology_version": "1.0.0",
  "observation_window_days": 10,
  "quantitative_features": {"key": "value"},
  "evidence_ids": ["<evidence_id from input>"]
}

Rules: BULLISH = advancing market with positive breadth; BEARISH = declining with negative breadth; \
NEUTRAL = mixed/sideways. TRENDING = consistent directional; RANGING = choppy. \
LOW volatility < 12% annualized; NORMAL 12-25%; HIGH > 25%.\
"""

_CATALYST_ASSESSMENT_SYSTEM_PROMPT = """\
You are a financial research analyst. Analyze the SEC filings and news for each symbol \
and return ONLY a JSON object — no prose, no markdown, no explanation.

Required JSON schema:
{
  "catalysts": [
    {
      "symbol": "<ticker>",
      "status": "<CONFIRMED|UNVERIFIED|CONFLICTING|NONE_FOUND|UNKNOWN>",
      "category": "<EARNINGS|GUIDANCE|SEC_FILING|REGULATORY|MACRO|INDUSTRY|OTHER|null>",
      "publication_time": "<ISO8601Z or null>",
      "availability_time": "<ISO8601Z or null>",
      "source_reference": "<URL or reference>",
      "factual_summary": "<1-2 factual sentences>",
      "evidence_ids": ["<evidence_id from input>"]
    }
  ]
}

Rules: CONFIRMED = strong specific catalyst; UNVERIFIED = unclear; CONFLICTING = mixed signals; \
NONE_FOUND = no catalyst identified. Include one entry per symbol.\
"""

_CANDIDATE_RANKING_SYSTEM_PROMPT = """\
You are a quantitative portfolio analyst. Rank the trading candidates using regime and catalyst \
intelligence, and return ONLY a JSON object — no prose, no markdown, no explanation.

Required JSON schema:
{
  "candidate_snapshot_id": "<from context>",
  "candidate_content_digest": "<from context>",
  "ranking_method_id": "llm-contextual-ranking-v1",
  "ranking_method_version": "1.0.0",
  "feature_definition_version": "1.0.0",
  "completeness": "<COMPLETE|PARTIAL|INSUFFICIENT>",
  "rankings": [
    {
      "symbol": "<ticker>",
      "baseline_rank": <original integer rank>,
      "contextual_rank": <adjusted integer rank, 1=best>,
      "feature_contributions": {"catalyst_boost": 0.0, "regime_alignment": 0.0},
      "evidence_ids": ["<evidence_id from input>"]
    }
  ]
}

Rules: lower contextual_rank = higher priority. Boost CONFIRMED EARNINGS catalysts in BULLISH \
TRENDING regime. Penalize CONFLICTING catalysts. Include ALL candidates.\
"""


def _extract_llm_json(text: str) -> dict:
    """Extract a JSON object from an LLM response, stripping markdown code fences."""
    text = text.strip()
    if text.startswith("```"):
        lines = text.split("\n")[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return json.loads(text)


async def _trigger_llm_enhancement(
    snap_id: str,
    session_date: str,
    strategy_id: str,
    candidates: list[dict] | None = None,
    base_url: str = "",
    public_ctx: dict | None = None,
    paper_ctx: dict | None = None,
) -> None:
    """Fire-and-forget LLM enhancement — fetches data, calls LLM, publishes typed intelligence.

    For each of the 3 deterministic skills this function:
    1. Fetches relevant market/catalyst data from the alt-agi proxy endpoints
    2. Fetches the deterministic intelligence record ID (for supersedes_id)
    3. Sends a structured system prompt (with schema) + user data to the LLM
    4. Parses the JSON response and publishes a new intelligence record via REST

    Each skill stage is independently exception-guarded — a failure in market-regime
    does not prevent catalyst-research from running. Never blocks the critical path.
    """
    llm_base, llm_key, llm_model = resolve_llm_config(settings)
    if not llm_base:
        return

    provider = (settings.LLM_PROVIDER or "hermes").lower()
    model_id = f"{provider}-{llm_model}"
    api_base = base_url or settings.API_URL
    token = settings.API_TOKEN
    hdrs = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    cands = candidates or []

    # Context dict for intelligence records. Falls back gracefully if not passed.
    ctx: dict[str, Any] = {
        "installation_id": settings.PIPELINE_INSTALLATION_ID,
        "source_type": "PUBLIC_OBSERVATION",
        "strategy_id": strategy_id,
        "session_date": session_date,
        "environment": settings.ENVIRONMENT,
        "account_ref": "",
        "strategy_version": "1.0.0",
        "config_digest": "",
        "data_feed": "",
    }
    if public_ctx:
        ctx = {**public_ctx, "source_type": "PUBLIC_OBSERVATION"}
    rank_ctx: dict[str, Any] = paper_ctx if paper_ctx else ctx

    async def _fetch(client: httpx.AsyncClient, path: str, params: dict | None = None) -> dict:
        try:
            resp = await client.get(f"{api_base}{path}", headers=hdrs, params=params or {})
            return resp.json() if resp.status_code == 200 else {}
        except Exception:
            return {}

    async def _publish(client: httpx.AsyncClient, record: dict) -> None:
        try:
            await client.post(f"{api_base}/v1/intelligence", json=record, headers=hdrs, timeout=30)
        except Exception as exc:
            logger.debug("pipeline: LLM intelligence publish failed: %s", exc)

    async def _det_id(client: httpx.AsyncClient, output_type: str) -> str | None:
        """Return the deterministic record ID to supersede, or None."""
        data = await _fetch(client, "/v1/intelligence", {
            "typed_output_type": output_type,
            "strategy_id": strategy_id,
            "session_date": session_date,
            "exclude_expired": "true",
            "limit": "1",
        })
        items = data.get("items", [])
        if items and items[0].get("model_id") == "deterministic":
            return items[0]["intelligence_id"]
        return None

    async with httpx.AsyncClient(timeout=30) as client:

        # ── 1. Market Regime ──────────────────────────────────────────────────
        try:
            supersede_id = await _det_id(client, "MarketRegimeAssessment")
            regime_data = await _fetch(client, "/v1/market-data/regime-inputs", {"days": "10"})

            as_of = datetime.now(timezone.utc).isoformat()
            valid_until = datetime.now(timezone.utc).replace(
                hour=23, minute=59, second=59, microsecond=0
            ).isoformat()
            ev_id = f"ev-regime-llm-{session_date}"

            user_msg = (
                f"Session: {session_date}. Strategy: {strategy_id}.\n"
                f"Market data:\n{json.dumps(regime_data, default=str)}\n"
                f"Use evidence_id: {ev_id}"
            )
            resp = await call_llm(
                llm_base, llm_key, llm_model,
                prompt=user_msg,
                system_prompt=_MARKET_REGIME_SYSTEM_PROMPT,
                timeout=120,
            )
            typed_output = _extract_llm_json(resp["choices"][0]["message"]["content"])

            intel_id = f"intel-market-regime-{session_date}-{provider}"
            await _publish(client, {
                "intelligence_id": intel_id,
                "producer_run_id": f"llm-enhance-{uuid.uuid4().hex[:8]}",
                "skill_name": "market-regime",
                "skill_version": "1.0.0",
                "model_id": model_id,
                "context": ctx,
                "input_snapshot_ids": [snap_id],
                "as_of": as_of,
                "valid_until": valid_until,
                "status": "COMPLETE",
                "supersedes_id": supersede_id,
                "typed_output_type": "MarketRegimeAssessment",
                "typed_output": typed_output,
                "evidence": [{
                    "evidence_id": ev_id,
                    "source": "yahoo-finance-adapter",
                    "source_reference": "/v1/market-data/regime-inputs",
                    "observed_at": as_of,
                    "available_at": as_of,
                    "description": f"Yahoo Finance SPY+QQQ daily bars, session {session_date}",
                }],
                "findings": [{
                    "finding": (
                        f"LLM regime: direction={typed_output.get('direction')} "
                        f"structure={typed_output.get('structure')} "
                        f"volatility={typed_output.get('volatility')}"
                    ),
                    "evidence_ids": [ev_id],
                }],
                "metrics": {},
                "summary": (
                    f"LLM ({provider}) market regime for {session_date}: "
                    f"{typed_output.get('direction')} {typed_output.get('structure')} "
                    f"vol={typed_output.get('volatility')}"
                ),
                "limitations": [f"LLM inference from cached market data — provider={provider}"],
            })
            logger.info(
                "pipeline: LLM market-regime published session=%s provider=%s",
                session_date, provider,
            )
        except Exception as exc:
            logger.debug("pipeline: LLM market-regime enhancement failed (non-critical): %s", exc)

        # ── 2. Catalyst Research ──────────────────────────────────────────────
        try:
            supersede_id = await _det_id(client, "CatalystAssessment")
            symbols = [c["symbol"] for c in cands[:20]]

            if symbols:
                news_data = await _fetch(client, "/v1/market-data/news", {
                    "symbols": ",".join(symbols), "max_articles": "20",
                })
                filings_data: dict[str, Any] = {}
                for sym in symbols[:10]:
                    filings_data[sym] = await _fetch(client, "/v1/market-data/sec-filings", {
                        "symbol": sym, "forms": "8-K,10-Q", "max_results": "3",
                    })

                as_of = datetime.now(timezone.utc).isoformat()
                valid_until = datetime.now(timezone.utc).replace(
                    hour=23, minute=59, second=59, microsecond=0
                ).isoformat()
                ev_id = f"ev-catalyst-llm-{session_date}"

                user_msg = (
                    f"Session: {session_date}. Symbols: {', '.join(symbols)}.\n"
                    f"News:\n{json.dumps(news_data, default=str)}\n"
                    f"SEC filings:\n{json.dumps(filings_data, default=str)}\n"
                    f"Use evidence_id: {ev_id}"
                )
                resp = await call_llm(
                    llm_base, llm_key, llm_model,
                    prompt=user_msg,
                    system_prompt=_CATALYST_ASSESSMENT_SYSTEM_PROMPT,
                    timeout=120,
                )
                typed_output = _extract_llm_json(resp["choices"][0]["message"]["content"])

                intel_id = f"intel-catalyst-research-{session_date}-{provider}"
                await _publish(client, {
                    "intelligence_id": intel_id,
                    "producer_run_id": f"llm-enhance-{uuid.uuid4().hex[:8]}",
                    "skill_name": "catalyst-research",
                    "skill_version": "1.0.0",
                    "model_id": model_id,
                    "context": ctx,
                    "input_snapshot_ids": [snap_id],
                    "as_of": as_of,
                    "valid_until": valid_until,
                    "status": "COMPLETE",
                    "supersedes_id": supersede_id,
                    "typed_output_type": "CatalystAssessment",
                    "typed_output": typed_output,
                    "evidence": [{
                        "evidence_id": ev_id,
                        "source": "sec-edgar-adapter",
                        "source_reference": "/v1/market-data/sec-filings",
                        "observed_at": as_of,
                        "available_at": as_of,
                        "description": (
                            f"SEC EDGAR + Marketaux news for {', '.join(symbols[:5])}, "
                            f"session {session_date}"
                        ),
                    }],
                    "findings": [{
                        "finding": f"LLM catalyst analysis for {len(symbols)} symbols",
                        "evidence_ids": [ev_id],
                    }],
                    "metrics": {"symbol_count": str(len(symbols))},
                    "summary": (
                        f"LLM ({provider}) catalyst assessment for {len(symbols)} symbols, "
                        f"session {session_date}"
                    ),
                    "limitations": [f"LLM inference from SEC + news data — provider={provider}"],
                })
                logger.info(
                    "pipeline: LLM catalyst-research published session=%s provider=%s symbols=%d",
                    session_date, provider, len(symbols),
                )
        except Exception as exc:
            logger.debug("pipeline: LLM catalyst-research enhancement failed (non-critical): %s", exc)

        # ── 3. Opportunity Ranking ────────────────────────────────────────────
        try:
            supersede_id = await _det_id(client, "CandidateRanking")

            regime_intel = await _fetch(client, "/v1/intelligence", {
                "typed_output_type": "MarketRegimeAssessment",
                "strategy_id": strategy_id,
                "session_date": session_date,
                "exclude_expired": "true",
                "limit": "1",
            })
            catalyst_intel = await _fetch(client, "/v1/intelligence", {
                "typed_output_type": "CatalystAssessment",
                "strategy_id": strategy_id,
                "session_date": session_date,
                "exclude_expired": "true",
                "limit": "1",
            })
            snap_data = await _fetch(client, f"/v1/snapshots/{snap_id}")
            content_digest = snap_data.get("payload", {}).get("content_digest", "")

            as_of = datetime.now(timezone.utc).isoformat()
            valid_until = datetime.now(timezone.utc).replace(
                hour=23, minute=59, second=59, microsecond=0
            ).isoformat()
            ev_id = f"ev-ranking-llm-{session_date}"

            regime_output = (regime_intel.get("items") or [{}])[0].get("typed_output", {})
            catalyst_output = (catalyst_intel.get("items") or [{}])[0].get("typed_output", {})

            user_msg = (
                f"Session: {session_date}. Snapshot: {snap_id}. Digest: {content_digest}.\n"
                f"Candidates (baseline order): {json.dumps(cands[:20], default=str)}\n"
                f"Market regime: {json.dumps(regime_output, default=str)}\n"
                f"Catalyst intelligence: {json.dumps(catalyst_output, default=str)}\n"
                f"Use evidence_id: {ev_id}"
            )
            resp = await call_llm(
                llm_base, llm_key, llm_model,
                prompt=user_msg,
                system_prompt=_CANDIDATE_RANKING_SYSTEM_PROMPT,
                timeout=120,
            )
            typed_output = _extract_llm_json(resp["choices"][0]["message"]["content"])
            typed_output.setdefault("candidate_snapshot_id", snap_id)
            typed_output.setdefault("candidate_content_digest", content_digest)

            intel_id = f"intel-opportunity-ranking-{session_date}-{provider}-{snap_id[:8]}"
            await _publish(client, {
                "intelligence_id": intel_id,
                "producer_run_id": f"llm-enhance-{uuid.uuid4().hex[:8]}",
                "skill_name": "opportunity-ranking",
                "skill_version": "1.0.0",
                "model_id": model_id,
                "context": rank_ctx,
                "input_snapshot_ids": [snap_id],
                "as_of": as_of,
                "valid_until": valid_until,
                "status": "COMPLETE",
                "supersedes_id": supersede_id,
                "typed_output_type": "CandidateRanking",
                "typed_output": typed_output,
                "evidence": [{
                    "evidence_id": ev_id,
                    "source": "pipeline-llm-enhancement",
                    "source_reference": f"/v1/snapshots/{snap_id}",
                    "observed_at": as_of,
                    "available_at": as_of,
                    "description": (
                        f"LLM contextual ranking using regime+catalyst intelligence, "
                        f"session {session_date}"
                    ),
                }],
                "findings": [{
                    "finding": f"LLM ranking for {len(cands)} candidates, provider={provider}",
                    "evidence_ids": [ev_id],
                }],
                "metrics": {"candidate_count": str(len(cands))},
                "summary": (
                    f"LLM ({provider}) contextual ranking for {len(cands)} candidates, "
                    f"session {session_date}"
                ),
                "limitations": [f"LLM inference from regime+catalyst intelligence — provider={provider}"],
            })
            logger.info(
                "pipeline: LLM opportunity-ranking published session=%s provider=%s candidates=%d",
                session_date, provider, len(cands),
            )
        except Exception as exc:
            logger.debug("pipeline: LLM opportunity-ranking enhancement failed (non-critical): %s", exc)

        logger.info(
            "pipeline: LLM enhancement complete provider=%s session=%s",
            provider, session_date,
        )


# Backward-compatible alias — existing tests reference the old name
_trigger_hermes_enhancement = _trigger_llm_enhancement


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
