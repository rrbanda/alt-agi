import asyncio
from datetime import datetime, UTC

from fastapi import APIRouter, Depends, Query

from alt_agi.contracts.core import SourceType
from alt_agi.api.auth import enforce_environment, require_token
from alt_agi.config import settings
from alt_agi.market_calendar import session_date_et
from alt_agi.pipeline import runner as pipeline_runner
from alt_agi.contracts.core import SCHEMA_VERSION as CONTRACT_SCHEMA_VERSION
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import IntelligenceRepo, SnapshotRepo

router = APIRouter()


@router.get("/health")
async def health() -> dict:
    """Unauthenticated liveness check — cheap: a SELECT 1 bounded to 2 seconds.

    If the DuckDB writer thread is busy (e.g. a large backup export) the probe still
    answers promptly with status=degraded instead of hanging the liveness probe.
    """
    db = get_duck()
    try:
        db_ok = await asyncio.wait_for(db.ready(), timeout=2.0)
    except TimeoutError:
        db_ok = False
    schema_version = None
    if db_ok:
        try:
            schema_version = await asyncio.wait_for(db.current_schema_version(), timeout=2.0)
        except TimeoutError:
            db_ok = False
    # Agent tier: cached gateway probe only — /health never calls the gateway, and the
    # tier's state never changes alt-agi's own status.
    from alt_agi.agent_tier import gateway  # noqa: PLC0415

    gw = gateway.cached()
    agent_tier = {
        "required": settings.agent_required,
        "configured": bool(settings.AGENT_URL),
        "gateway_up": gw.get("up") if gw else None,
        "gateway_checked_at": gw.get("checked_at") if gw else None,
    }
    return {
        "status": "ok" if db_ok else "degraded",
        "database": "ready" if db_ok else "unavailable",
        "schema_version": schema_version,  # DuckDB metadata.schema_version (migrations applied)
        "contract_version": CONTRACT_SCHEMA_VERSION,
        "db_engine": "duckdb",
        "agent_tier": agent_tier,
    }


@router.get("/health/trading-ready")
async def trading_ready(
    strategy_id: str = Query("ALT-ORB-01", description="Strategy identifier"),
    environment: str = Query("paper", description="Environment: paper or live"),
    _auth=Depends(require_token),
) -> dict:
    """Deep trading-readiness check for autonomous paper execution.

    Verifies that alt-agi has everything the ORB worker needs to gate candidates:
    - DuckDB live
    - Pipeline enabled and error-free
    - Today's CANDIDATES snapshot received from alt-backend
    - Today's CandidateRanking published (COMPLETE, not expired, not a fixture)

    Does NOT check the ORB worker side (ALTOGUARDA_PAPER_AUTONOMOUS_APPROVED,
    Alpaca keys, PostgreSQL). Use alt-backend's GET /api/v1/health/ready for those.

    Returns HTTP 200 with ready=false when blocked — not a 503 — so callers can
    read the blockers list rather than handling an exception.
    """
    enforce_environment(_auth, environment)
    db = get_duck()
    now = datetime.now(UTC)
    today = session_date_et(now)
    blockers: list[str] = []
    notes: list[str] = []
    checks: dict = {}

    # 1. DuckDB
    db_ok = await db.ready()
    checks["db"] = {"ok": db_ok}
    if not db_ok:
        blockers.append("DATABASE_UNAVAILABLE")

    # 2. Pipeline
    ps = pipeline_runner.get_status()
    pipeline_enabled = bool(ps.get("enabled"))
    pipeline_error = ps.get("last_error")
    checks["pipeline"] = {
        "ok": pipeline_enabled and not pipeline_error,
        "enabled": pipeline_enabled,
        "running": ps.get("running"),
        "last_run_session": ps.get("last_run_session"),
        "last_error": pipeline_error,
        "total_errors": ps.get("total_errors", 0),
    }
    if not pipeline_enabled:
        blockers.append("PIPELINE_DISABLED")
    if pipeline_error:
        blockers.append(f"PIPELINE_ERROR: {str(pipeline_error)[:120]}")

    # 3. Today's CANDIDATES snapshot (source data for the ranking)
    snap_repo = SnapshotRepo(db)
    snaps = await snap_repo.list(
        snapshot_type="CANDIDATES",
        strategy_id=strategy_id,
        session_date=today,
        environment=environment,
        exclude_fixtures=True,
        limit=1,
    )
    if snaps:
        snap = snaps[0]
        payload = snap.get("payload") or {}
        candidate_count = len(payload.get("candidates", []))
        checks["candidates_snapshot"] = {
            "ok": True,
            "snapshot_id": snap.get("snapshot_id"),
            "candidate_count": candidate_count,
            "quality": snap.get("quality"),
            "observed_at": snap.get("observed_at"),
        }
        if candidate_count == 0:
            notes.append("CANDIDATES snapshot is present but has zero candidates")
    else:
        checks["candidates_snapshot"] = {"ok": False}
        blockers.append("NO_CANDIDATES_SNAPSHOT_TODAY — backend has not pushed today's watchlist")

    # 4. Today's CandidateRanking intelligence record
    intel_repo = IntelligenceRepo(db)
    rankings = await intel_repo.list(
        skill_name="opportunity-ranking",
        strategy_id=strategy_id,
        environment=environment,
        session_date=today,
        exclude_expired=True,
        exclude_fixtures=True,
        exclude_superseded=True,
        limit=1,
    )
    if rankings:
        rec = rankings[0]
        status = rec.get("status")
        complete = status == "COMPLETE"
        source_type = (rec.get("context") or {}).get("source_type", "")
        is_fixture = source_type in (SourceType.SYNTHETIC_FIXTURE.value, SourceType.QUARANTINED_FIXTURE.value)
        valid_until_str = rec.get("valid_until")
        expired = True
        if valid_until_str:
            try:
                vu = datetime.fromisoformat(str(valid_until_str).replace("Z", "+00:00"))
                expired = vu < now
            except (ValueError, TypeError):
                pass
        model_id = rec.get("model_id", "")
        is_deterministic = model_id == "deterministic" or not model_id
        ranking_ok = complete and not is_fixture and not expired
        checks["candidate_ranking"] = {
            "ok": ranking_ok,
            "status": status,
            "complete": complete,
            "expired": expired,
            "fixture": is_fixture,
            "model_id": model_id or "deterministic",
            "agent_enriched": not is_deterministic,
            "as_of": rec.get("as_of"),
            "valid_until": rec.get("valid_until"),
        }
        if not complete:
            blockers.append(f"RANKING_NOT_COMPLETE: status={status}")
        if expired:
            blockers.append("RANKING_EXPIRED — pipeline must rerun to refresh")
        if not is_deterministic:
            notes.append(
                f"Ranking model_id={model_id!r} is not deterministic — the agent tier is off the "
                "order path and must not produce rankings; investigate the producer"
            )
    else:
        checks["candidate_ranking"] = {"ok": False}
        blockers.append("NO_CANDIDATE_RANKING_TODAY — pipeline has not produced opportunity-ranking for this session")

    # 5. Pre-market scan (informational — not a blocker, pipeline is fail-open on missing gap data)
    premarket_records = await intel_repo.list(
        skill_name="premarket-scan",
        strategy_id=strategy_id,
        environment=environment,
        session_date=today,
        exclude_fixtures=True,
        limit=1,
    )
    if premarket_records:
        pm_rec = premarket_records[0]
        pm_typed = pm_rec.get("typed_output") or {}
        pm_candidates = pm_typed.get("candidates", []) if isinstance(pm_typed, dict) else []
        pm_ok = pm_rec.get("status") == "COMPLETE"
        checks["premarket_scan"] = {
            "ok": pm_ok,
            "status": pm_rec.get("status"),
            "candidate_count": len(pm_candidates),
            "as_of": pm_rec.get("as_of"),
        }
        if not pm_ok:
            notes.append(
                "PREMARKET_SCAN incomplete — gap_quality and premarket_vol signals may be 0 for all candidates"
            )
    else:
        checks["premarket_scan"] = {"ok": False, "status": None, "candidate_count": 0}
        notes.append(
            "NO_PREMARKET_SCAN today — gap_quality and premarket_vol signals are 0 for all candidates "
            "(pipeline runs in OR-time-only mode; fires 08:00-09:28 ET)"
        )

    # 6. Pipeline configuration notes (informational — ORB worker config not visible from here)
    checks["pipeline_config"] = {
        "installation_id": settings.PIPELINE_INSTALLATION_ID,
        "agent_enabled": bool(settings.AGENT_URL),
    }
    notes.append(
        "Gate uses the deterministic ranking only — the agent tier "
        f"({'configured' if settings.AGENT_URL else 'not configured'}) is off the order path "
        "(post-close debrief and on-demand advisory analysis)"
    )
    notes.append(
        "ORB worker gate status (AUTONOMOUS_APPROVED, Alpaca keys, PostgreSQL) — "
        "check alt-backend GET /api/v1/health/ready"
    )
    notes.append(
        "Gate threshold: ALT_AGI_GATE_THRESHOLD=0.5 in ORB worker — "
        "top 50% by contextual_rank are 'approved', bottom 50% are 'doubtful'. "
        "Monitor approved/doubtful split ratio after formula upgrade (v2 weights)."
    )

    ready = len(blockers) == 0
    verdict = "READY" if ready else ("DOWN" if not db_ok else "BLOCKED")

    return {
        "ready": ready,
        "verdict": verdict,
        "session_date": today,
        "strategy_id": strategy_id,
        "environment": environment,
        "as_of": now.isoformat(),
        "checks": checks,
        "blockers": blockers,
        "notes": notes,
    }
