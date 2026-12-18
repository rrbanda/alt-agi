"""Session summary endpoint — single call for a UI to build a session dashboard.

GET /v1/session/today returns a composite view of:
- Today's intelligence records per skill (latest valid, with typed_output)
- Pipeline status and last run
- DB health
- Active generation entries
- Gap scanner results (if requested)

This avoids a UI needing 6 separate API calls to render a session dashboard.
All Decimal values are rounded to 4 significant figures for display.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, Query
from fastapi import Path as PathParam
from fastapi.responses import StreamingResponse

from alt_agi.api.auth import enforce_environment, require_token
from alt_agi.storage.duckdb_database import get_duck, get_generation_registry
from alt_agi.storage.duckdb_repositories import IntelligenceRepo, SnapshotRepo
from alt_agi.pipeline import runner as pipeline_runner
from alt_agi import events as event_bus

router = APIRouter(prefix="/v1/session", tags=["session"])
logger = logging.getLogger(__name__)


def _today_utc() -> str:
    # Name kept for merge-friendliness; returns the US/Eastern session date.
    from alt_agi.market_calendar import session_date_et  # noqa: PLC0415
    return session_date_et()


def _round_decimals(obj: Any, dp: int = 4) -> Any:
    """Recursively round decimal strings in a JSON-serializable object for UI display."""
    if isinstance(obj, dict):
        return {k: _round_decimals(v, dp) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round_decimals(i, dp) for i in obj]
    if isinstance(obj, str):
        try:
            f = float(obj)
            # Only round if it looks like a long decimal — leave short strings alone
            if "." in obj and len(obj) > 8:
                return str(round(f, dp))
        except ValueError:
            pass
    return obj


_SKILL_ORDER = [
    "market-regime",
    "catalyst-research",
    "opportunity-ranking",
    "portfolio-analysis",
    "execution-analysis",
    "performance-evaluation",
    "strategy-optimization",
    "quantitative-research",
]


@router.get("/today")
async def session_today(
    strategy_id: str = Query(..., description="Strategy identifier, e.g. ALT-ORB-01"),
    environment: str = Query("paper", description="Environment: paper or live"),
    include_evidence: bool = Query(False, description="Include full evidence array in each record"),
    include_metrics: bool = Query(True, description="Include metrics dict in each record"),
    _auth=Depends(require_token),
) -> dict:
    """Single-call session dashboard for a UI.

    Returns today's intelligence records per skill (latest valid), pipeline status,
    active generation entries, DB health, and candidate snapshot summary.

    All Decimal strings are rounded to 4dp for display. Pass include_evidence=true
    to get the full evidence chain for drill-down views.

    Example:
        GET /v1/session/today?strategy_id=ALT-ORB-01&environment=paper
    """
    enforce_environment(_auth, environment)
    db = get_duck()
    today = _today_utc()
    now_iso = datetime.now(timezone.utc).isoformat()

    intel_repo = IntelligenceRepo(db)
    snap_repo = SnapshotRepo(db)

    # ── 1. Latest intelligence per skill — all 8 fetched concurrently ───────────
    async def _fetch_skill(skill: str) -> tuple[str, dict[str, Any]]:
        rows = await intel_repo.list(
            skill_name=skill,
            strategy_id=strategy_id,
            environment=environment,
            session_date=today,
            exclude_expired=True,
            exclude_fixtures=True,
            exclude_superseded=True,
            limit=1,
        )
        if rows:
            rec = rows[0]
            entry: dict[str, Any] = {
                "intelligence_id": rec.get("intelligence_id"),
                "status": rec.get("status"),
                "model_id": rec.get("model_id"),
                "as_of": rec.get("as_of"),
                "valid_until": rec.get("valid_until"),
                "recorded_at": rec.get("recorded_at"),
                "summary": rec.get("summary"),
                "typed_output_type": rec.get("typed_output_type"),
                "typed_output": _round_decimals(rec.get("typed_output")),
                "supersedes_id": rec.get("supersedes_id"),
                "has_record": True,
            }
            if include_metrics:
                entry["metrics"] = _round_decimals(rec.get("metrics", {}))
            if include_evidence:
                entry["evidence"] = rec.get("evidence", [])
            if rec.get("limitations"):
                entry["limitations"] = rec["limitations"]
        else:
            entry = {"has_record": False, "status": None}
        return skill, entry

    skill_results = await asyncio.gather(*[_fetch_skill(s) for s in _SKILL_ORDER])
    skills: dict[str, Any] = dict(skill_results)

    # ── 2. Today's candidate snapshot summary ─────────────────────────────────
    candidate_snaps = await snap_repo.list(
        snapshot_type="CANDIDATES",
        strategy_id=strategy_id,
        session_date=today,
        environment=environment,
        exclude_fixtures=True,
        limit=1,
    )
    candidates_summary: dict[str, Any] = {"available": False}
    if candidate_snaps:
        snap = candidate_snaps[0]
        payload = snap.get("payload", {})
        cands = payload.get("candidates", [])
        candidates_summary = {
            "available": True,
            "snapshot_id": snap.get("snapshot_id"),
            "candidate_count": len(cands),
            "content_digest": snap.get("content_digest"),
            "observed_at": snap.get("observed_at"),
            "quality": snap.get("quality"),
            "top_symbols": [c.get("symbol") for c in cands[:5] if isinstance(c, dict)],
        }

    # ── 3. Pipeline status ────────────────────────────────────────────────────
    pipeline = pipeline_runner.get_status()
    pipeline_summary = {
        "enabled": pipeline.get("enabled"),
        "running": pipeline.get("running"),
        "last_run_session": pipeline.get("last_run_session"),
        "last_run_result": pipeline.get("last_run_result"),
        "last_error": pipeline.get("last_error"),
        "total_runs": pipeline.get("total_runs"),
        "total_errors": pipeline.get("total_errors"),
        "last_run": pipeline.get("recent_runs", [{}])[-1] if pipeline.get("recent_runs") else None,
    }

    # ── 4. Active generation (what's being produced right now) ───────────────
    generating = get_generation_registry()

    # ── 5. DB health (lightweight) ────────────────────────────────────────────
    db_stats = await db.table_stats()
    db_health = {
        "intelligence_records": db_stats["tables"].get("intelligence", 0),
        "snapshot_records": db_stats["tables"].get("snapshots", 0),
        "file_size_mb": db_stats.get("file_size_mb"),
    }

    # ── 5b. Ops alerts (environment-neutral + this principal's environments) ──
    try:
        from alt_agi.ops import alerts as alerts_mod  # noqa: PLC0415
        alert_state = await alerts_mod.summary(
            db, environments=getattr(_auth, "environments", None), status="firing", limit=5)
        alerts_summary = {
            "firing_total": alert_state["counts"]["firing_total"],
            "firing_by_severity": alert_state["counts"]["firing_by_severity"],
            "monitoring": alert_state["monitoring"],
            "latest": [{k: a.get(k) for k in ("fingerprint", "source", "alertname", "severity",
                                              "summary", "starts_at", "last_seen")}
                       for a in alert_state["alerts"]],
        }
    except Exception as exc:  # the dashboard must render without the alerts block
        logger.warning("session/today: ops alerts unavailable: %s", exc)
        alerts_summary = {"error": "unavailable"}

    # ── 6. Skill readiness summary ────────────────────────────────────────────
    complete_skills = [s for s, v in skills.items() if v.get("status") == "COMPLETE"]
    missing_skills = [s for s, v in skills.items() if not v.get("has_record")]
    ranking_ready = "opportunity-ranking" in complete_skills

    return {
        "session_date": today,
        "strategy_id": strategy_id,
        "environment": environment,
        "as_of": now_iso,
        "readiness": {
            "ranking_ready": ranking_ready,
            "complete_skills": complete_skills,
            "missing_skills": missing_skills,
            "skills_complete": len(complete_skills),
            "skills_total": len(_SKILL_ORDER),
        },
        "candidates": candidates_summary,
        "skills": skills,
        "pipeline": pipeline_summary,
        "generating": generating,
        "db": db_health,
        "alerts": alerts_summary,
    }


@router.get("/history")
async def session_history(
    session_date: str = Query(..., description="Session date YYYY-MM-DD"),
    strategy_id: str = Query(..., description="Strategy identifier, e.g. ALT-ORB-01"),
    environment: str = Query("paper", description="Environment: paper or live"),
    include_evidence: bool = Query(False, description="Include full evidence array"),
    include_metrics: bool = Query(True, description="Include metrics dict"),
    _auth=Depends(require_token),
) -> dict:
    """Same shape as /today but for any past session date.

    Allows a dashboard to browse historical sessions — click a date,
    get the market regime, catalyst assessments, and rankings for that day.
    """
    enforce_environment(_auth, environment)
    db = get_duck()
    now_iso = datetime.now(timezone.utc).isoformat()

    intel_repo = IntelligenceRepo(db)
    snap_repo = SnapshotRepo(db)

    async def _fetch_skill(skill: str) -> tuple[str, dict]:
        rows = await intel_repo.list(
            skill_name=skill,
            strategy_id=strategy_id,
            environment=environment,
            session_date=session_date,
            exclude_expired=False,   # historical — don't filter by expiry
            exclude_fixtures=True,
            exclude_superseded=True,
            limit=1,
        )
        if rows:
            rec = rows[0]
            entry: dict = {
                "intelligence_id":    rec.get("intelligence_id"),
                "status":             rec.get("status"),
                "model_id":           rec.get("model_id"),
                "as_of":              rec.get("as_of"),
                "valid_until":        rec.get("valid_until"),
                "recorded_at":        rec.get("recorded_at"),
                "summary":            rec.get("summary"),
                "typed_output_type":  rec.get("typed_output_type"),
                "typed_output":       _round_decimals(rec.get("typed_output")),
                "supersedes_id":      rec.get("supersedes_id"),
                "has_record":         True,
            }
            if include_metrics:
                entry["metrics"] = _round_decimals(rec.get("metrics", {}))
            if include_evidence:
                entry["evidence"] = rec.get("evidence", [])
            if rec.get("limitations"):
                entry["limitations"] = rec["limitations"]
        else:
            entry = {"has_record": False, "status": None}
        return skill, entry

    skill_results = await asyncio.gather(*[_fetch_skill(s) for s in _SKILL_ORDER])
    skills = dict(skill_results)

    candidate_snaps = await snap_repo.list(
        snapshot_type="CANDIDATES",
        strategy_id=strategy_id,
        session_date=session_date,
        environment=environment,
        exclude_fixtures=True,
        limit=1,
    )
    candidates_summary: dict = {"available": False}
    if candidate_snaps:
        snap = candidate_snaps[0]
        payload = snap.get("payload", {})
        cands = payload.get("candidates", [])
        candidates_summary = {
            "available":        True,
            "snapshot_id":      snap.get("snapshot_id"),
            "candidate_count":  len(cands),
            "content_digest":   snap.get("content_digest"),
            "observed_at":      snap.get("observed_at"),
            "quality":          snap.get("quality"),
            "top_symbols":      [c.get("symbol") for c in cands[:5] if isinstance(c, dict)],
        }

    complete_skills = [s for s, v in skills.items() if v.get("status") == "COMPLETE"]
    missing_skills  = [s for s, v in skills.items() if not v.get("has_record")]

    return {
        "session_date": session_date,
        "strategy_id":  strategy_id,
        "environment":  environment,
        "as_of":        now_iso,
        "readiness": {
            "ranking_ready":    "opportunity-ranking" in complete_skills,
            "complete_skills":  complete_skills,
            "missing_skills":   missing_skills,
            "skills_complete":  len(complete_skills),
            "skills_total":     len(_SKILL_ORDER),
        },
        "candidates": candidates_summary,
        "skills":     skills,
    }


_SSE_OPENAPI_EXTRA = {
    "responses": {
        "200": {
            "description": "Server-Sent Events stream — text/event-stream",
            "content": {
                "text/event-stream": {
                    "schema": {
                        "type": "string",
                        "description": (
                            "SSE stream. Each event has the format:\n\n"
                            "```\nid: <integer>\nevent: <type>\ndata: <json>\n\n```\n\n"
                            "**Event types and their data shapes:**\n\n"
                            "- `intelligence_published`: `{intelligence_id, skill_name, typed_output_type, status, model_id, summary, session_date, strategy_id, ts}`\n"
                            "- `pipeline_started`: `{snapshot_id, symbols, symbol_count, strategy_id, ts}`\n"
                            "- `pipeline_step_started`: `{step, snapshot_id, strategy_id, ts}`\n"
                            "- `pipeline_step_complete`: `{step, status, snapshot_id, strategy_id, ts}` — step is market-regime|catalyst-research|opportunity-ranking\n"
                            "- `pipeline_complete`: `{snapshot_id, session_date, elapsed_seconds, steps, strategy_id, ts}`\n"
                            "- `pipeline_error`: `{snapshot_id, error, elapsed_seconds, strategy_id, ts}`\n"
                            "- `intelligence_superseded`: `{intelligence_id, supersedes_id, skill_name, typed_output_type, model_id, session_date}`\n"
                            "- `resync`: `{reason, last_event_id}` — subscriber was too slow and was dropped; the stream ends. Reconnect with Last-Event-ID.\n"
                            "- `generation_started`: `{typed_output_type, producer, snapshot_id, started_at, strategy_id, ts}`\n"
                            "- `generation_complete`: `{typed_output_type, strategy_id, ts}`\n"
                            "- `agent_run_started`: `{run_id, skill, environment}`\n"
                            "- `agent_run_finished`: `{run_id, skill, environment, status, verified, outcome}`\n"
                            "- `agent_run_skipped`: `{run_id, skill, environment, reason}`\n"
                            "- `ops_alert`: `{fingerprint, source, alertname, severity, status, summary, starts_at, ends_at, last_seen[, environment]}` — an ops alert fired/resolved/changed severity (GET /v1/ops/alerts). Environment-neutral (strategy_id null); one tagged paper/live is only sent to principals allowed that environment\n"
                            "- `heartbeat`: `{type, ts, subscribers}` — sent every 15s, not in event history\n\n"
                            "Intelligence and pipeline_* events also carry `source_type` and `environment` of the "
                            "record/snapshot they describe; a token with an `environments` list only receives "
                            "PUBLIC_OBSERVATION events and events in its allowed environments."
                        ),
                        "example": (
                            "id: 42\nevent: pipeline_complete\n"
                            'data: {"id":42,"type":"pipeline_complete","strategy_id":"ALT-ORB-01",'
                            '"ts":"2026-11-28T09:36:04Z","data":{"snapshot_id":"candidates-20261128",'
                            '"elapsed_seconds":23.4,"session_date":"2026-11-28"}}\n\n'
                        ),
                    }
                }
            },
        }
    }
}


def sse_event_visible(principal: Any, event: dict) -> bool:
    """Environment-restricted principals only see events about data they could read.

    Intelligence and pipeline events carry ``source_type`` / ``environment`` of the
    record or snapshot they describe: PUBLIC_OBSERVATION is always visible, account-
    scoped events only in the principal's allowed environments. An event with only an
    ``environment`` is checked against the environment list; events with neither
    (heartbeats, agent-run notices) are visible.
    """
    data = event.get("data") or {}
    if not isinstance(data, dict):
        return True
    if "source_type" in data:
        can = getattr(principal, "can_access_record", None)
        return can is None or can(data.get("source_type"), data.get("environment"))
    if data.get("environment"):
        can_env = getattr(principal, "can_access_environment", None)
        return can_env is None or can_env(data.get("environment"))
    return True


@router.get("/stream", openapi_extra=_SSE_OPENAPI_EXTRA)
async def session_stream(
    strategy_id: str = Query(..., description="Strategy identifier to subscribe to"),
    event_types: str | None = Query(
        None,
        description="Comma-separated event types to filter (default: all). "
                    "Options: intelligence_published, pipeline_started, pipeline_step_started, "
                    "pipeline_step_complete, pipeline_complete, pipeline_error, "
                    "generation_started, generation_complete, agent_run_started, "
                    "agent_run_finished, agent_run_skipped, ops_alert",
    ),
    last_event_id: int | None = Query(None, alias="Last-Event-ID", description="Resume from event ID"),
    last_event_id_header: str | None = Header(
        None, alias="Last-Event-ID",
        description="Standard SSE reconnect header (sent automatically by EventSource)",
    ),
    _auth=Depends(require_token),
) -> StreamingResponse:
    """Server-Sent Events stream for real-time session updates.

    Browser-compatible SSE endpoint. Connect once and receive push events
    when intelligence is published, pipeline steps complete, or generation
    state changes — no polling required.

    Reconnect: the Last-Event-ID header (sent automatically by EventSource) or
    ?Last-Event-ID=<id> replays missed events from the in-memory ring buffer
    (last 50 events). A subscriber that falls more than 100 events behind is
    dropped: it receives a final `resync` event and the stream closes, so the
    client reconnects and replays instead of silently missing events.

    Event types:
    - intelligence_published: new typed intelligence record stored
    - pipeline_step_started / pipeline_step_complete: skill chain progress
    - pipeline_complete: CandidateRanking ready, gate can activate
    - pipeline_error: pipeline failed or hit circuit breaker
    - heartbeat: 15s keep-alive (not in event history)

    Browser example:
        const es = new EventSource(
            '/v1/session/stream?strategy_id=ALT-ORB-01',
            {headers: {Authorization: 'Bearer token'}}
        )
        es.addEventListener('pipeline_complete', e => updateDashboard(JSON.parse(e.data)))
        es.addEventListener('intelligence_published', e => console.log(JSON.parse(e.data)))
    """
    etypes_list = [t.strip() for t in event_types.split(",")] if event_types else None
    resume_from = last_event_id
    if resume_from is None and last_event_id_header:
        try:
            resume_from = int(last_event_id_header.strip())
        except ValueError:
            resume_from = None

    principal = _auth

    def _visible(event: dict) -> bool:
        return sse_event_visible(principal, event)

    async def generate():
        q = event_bus.subscribe(strategy_id=strategy_id, event_types=etypes_list)
        if q is None:
            yield 'event: error\ndata: {"message": "Connection limit reached (100 max)"}\n\n'
            return

        last_sent = resume_from or 0
        try:
            # Replay missed events on reconnect
            etypes_frozen = frozenset(etypes_list) if etypes_list else None
            for missed in event_bus.history_since(resume_from, strategy_id, etypes_frozen):
                last_sent = max(last_sent, missed["id"])
                if not _visible(missed):
                    continue
                yield (
                    f"id: {missed['id']}\n"
                    f"event: {missed['type']}\n"
                    f"data: {json.dumps(missed)}\n\n"
                )

            # Browser reconnect delay hint
            yield "retry: 3000\n\n"

            while True:
                if getattr(q, "dropped", False):
                    # Evicted as too slow: end the stream so the client reconnects
                    # with Last-Event-ID instead of heartbeating with no events.
                    payload = {"reason": "subscriber_too_slow", "last_event_id": last_sent}
                    yield f"event: resync\ndata: {json.dumps(payload)}\n\n"
                    return
                try:
                    event = await asyncio.wait_for(q.get(), timeout=15.0)
                    if event["id"] <= last_sent:
                        continue  # already delivered via replay
                    last_sent = event["id"]
                    if not _visible(event):
                        continue
                    yield (
                        f"id: {event['id']}\n"
                        f"event: {event['type']}\n"
                        f"data: {json.dumps(event)}\n\n"
                    )
                except asyncio.TimeoutError:
                    # Heartbeat keeps proxies and load balancers from closing the connection
                    hb = {
                        "type": "heartbeat",
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "subscribers": event_bus.subscriber_count(),
                    }
                    yield f"event: heartbeat\ndata: {json.dumps(hb)}\n\n"

        except asyncio.CancelledError:
            pass
        finally:
            event_bus.unsubscribe(q)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # nginx: disable response buffering for SSE
            "Connection": "keep-alive",
        },
    )


@router.get("/events/stats")
async def events_stats(_auth=Depends(require_token)) -> dict:
    """SSE event bus statistics — active subscriber connections and ring buffer state."""
    return {
        "active_subscribers": event_bus.subscriber_count(),
        "max_subscribers": 100,
        "history_size": len(event_bus._EVENT_HISTORY),
        "history_max": 50,
    }


@router.get("/dates")
async def session_dates(
    strategy_id: str = Query(..., description="Strategy identifier, e.g. ALT-ORB-01"),
    environment: str = Query("paper", description="Environment: paper or live"),
    limit: int = Query(30, ge=1, le=90, description="Max dates to return"),
    _auth=Depends(require_token),
) -> dict:
    """List session dates that have intelligence records — use to populate a date picker.

    Returns dates in descending order (most recent first). The UI can call this
    once to know which dates are available before calling /history for details.
    Only dates with at least one COMPLETE, operational (environment-isolated,
    non-fixture) intelligence record are included.
    """
    enforce_environment(_auth, environment)
    db = get_duck()
    intel_repo = IntelligenceRepo(db)
    dates = await intel_repo.complete_session_dates(
        strategy_id=strategy_id, environment=environment, limit=limit,
    )

    return {
        "strategy_id": strategy_id,
        "environment": environment,
        "dates": dates,
        "count": len(dates),
    }


# ── "explain my day" ──────────────────────────────────────────────────────────
_ACCOUNT_SOURCE_TYPES = {"paper": "PAPER_ACTUAL", "live": "LIVE_ACTUAL"}


@router.get("/{session_date}/explanations")
async def session_explanations(
    session_date: str = PathParam(..., pattern=r"^\d{4}-\d{2}-\d{2}$", description="Session date YYYY-MM-DD"),
    strategy_id: str = Query("ALT-ORB-01", description="Strategy identifier"),
    environment: str = Query("paper", pattern="^(paper|live)$",
                             description="Account environment (paper | live); never public"),
    _auth=Depends(require_token),
) -> dict:
    """"Explain my day": the latest VERIFIED session-debrief's per-trade explanations.

    Account data — read scope plus the principal's environment list, like the other
    account-scoped reads; only PAPER_ACTUAL / LIVE_ACTUAL records of the requested
    environment are considered (never public records). A record counts only when its
    producing agent run is ``verified`` (every explanation passed the server-side
    TRADE_OUTCOME / evidence checks at write time and again at run verification).
    ``coverage`` is the server-computed ``explanation_coverage`` (complete | incomplete +
    missing_symbols | not_assessed); ``trade_outcome.stale`` is true when a newer
    TRADE_OUTCOME snapshot for the date exists than the one the explanations cite.
    """
    from alt_agi.storage.agent_runs import AgentRunRepo  # noqa: PLC0415
    enforce_environment(_auth, environment)
    db = get_duck()
    source_type = _ACCOUNT_SOURCE_TYPES[environment]
    rows = await IntelligenceRepo(db).list(
        skill_name="session-debrief", strategy_id=strategy_id, environment=environment,
        session_date=session_date, source_type=source_type, typed_output_type="AdvisoryAnalysis",
        exclude_expired=False, exclude_fixtures=True, exclude_superseded=False, limit=50)
    latest_to = await SnapshotRepo(db).list(
        snapshot_type="TRADE_OUTCOME", source_type=source_type, strategy_id=strategy_id,
        session_date=session_date, environment=environment, exclude_fixtures=True, limit=1)
    latest_to_id = latest_to[0].get("snapshot_id") if latest_to else None
    out: dict[str, Any] = {"session_date": session_date, "strategy_id": strategy_id,
                           "environment": environment, "available": False}
    runs = AgentRunRepo(db)
    unverified = 0
    for rec in rows:                                       # newest first
        typed = rec.get("typed_output") if isinstance(rec.get("typed_output"), dict) else {}
        ctx = rec.get("context") or {}
        if (typed.get("analysis_kind") != "SESSION_DEBRIEF" or not typed.get("trade_explanations")
                or ctx.get("environment") != environment or ctx.get("source_type") != source_type):
            continue
        run = await runs.get(rec.get("producer_run_id") or "")
        if not run or not run.get("verified"):
            unverified += 1
            continue
        coverage = typed.get("explanation_coverage") or {"status": "not_assessed"}
        cited_to = coverage.get("trade_outcome_snapshot_id")
        explanations = typed.get("trade_explanations") or []
        return {**out, "available": True,
                "intelligence_id": rec.get("intelligence_id"),
                "producer_run_id": rec.get("producer_run_id"),
                "run_verified": True,
                "as_of": rec.get("as_of"),
                "summary": rec.get("summary"),
                "coverage": coverage,
                "complete": coverage.get("status") == "complete" and (latest_to_id in (None, cited_to)),
                "trade_outcome": {"snapshot_id": cited_to, "latest_snapshot_id": latest_to_id,
                                  "stale": bool(latest_to_id and cited_to and latest_to_id != cited_to)},
                "explanations": explanations,
                "entered": sum(1 for e in explanations if isinstance(e, dict) and e.get("action") == "entered"),
                "skipped": sum(1 for e in explanations if isinstance(e, dict) and e.get("action") == "skipped"),
                "limitations": rec.get("limitations") or [],
                "advisory_only": True}
    out["reason"] = (f"{unverified} session-debrief record(s) with explanations, none from a verified run"
                     if unverified else "no session-debrief with trade explanations for this date")
    out["trade_outcome"] = {"snapshot_id": None, "latest_snapshot_id": latest_to_id, "stale": False}
    return out
