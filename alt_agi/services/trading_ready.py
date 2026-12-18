"""Deep trading-readiness check behind GET /health/trading-ready.

Verifies that alt-agi has everything the ORB worker needs to gate candidates (DuckDB,
pipeline, today's CANDIDATES snapshot and CandidateRanking; the premarket scan is
informational). The pipeline status is passed in by the router (services sit below the
pipeline layer).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from alt_agi.config import settings
from alt_agi.contracts.core import SourceType
from alt_agi.storage.duckdb_repositories import IntelligenceRepo, SnapshotRepo

_FIXTURE_SOURCES = (SourceType.SYNTHETIC_FIXTURE.value, SourceType.QUARANTINED_FIXTURE.value)


@dataclass(frozen=True)
class ReadinessScope:
    strategy_id: str
    environment: str
    session_date: str
    now: datetime


@dataclass
class _Report:
    checks: dict[str, Any] = field(default_factory=dict)
    blockers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _check_pipeline(report: _Report, ps: dict[str, Any]) -> None:
    pipeline_enabled = bool(ps.get("enabled"))
    pipeline_error = ps.get("last_error")
    report.checks["pipeline"] = {
        "ok": pipeline_enabled and not pipeline_error,
        "enabled": pipeline_enabled,
        "running": ps.get("running"),
        "last_run_session": ps.get("last_run_session"),
        "last_error": pipeline_error,
        "total_errors": ps.get("total_errors", 0),
    }
    if not pipeline_enabled:
        report.blockers.append("PIPELINE_DISABLED")
    if pipeline_error:
        report.blockers.append(f"PIPELINE_ERROR: {str(pipeline_error)[:120]}")


async def _check_candidates(report: _Report, db: Any, scope: ReadinessScope) -> None:
    """Today's CANDIDATES snapshot (source data for the ranking)."""
    snaps = await SnapshotRepo(db).list(
        snapshot_type="CANDIDATES",
        strategy_id=scope.strategy_id,
        session_date=scope.session_date,
        environment=scope.environment,
        exclude_fixtures=True,
        limit=1,
    )
    if not snaps:
        report.checks["candidates_snapshot"] = {"ok": False}
        report.blockers.append("NO_CANDIDATES_SNAPSHOT_TODAY — backend has not pushed today's watchlist")
        return
    snap = snaps[0]
    payload = snap.get("payload") or {}
    candidate_count = len(payload.get("candidates", []))
    report.checks["candidates_snapshot"] = {
        "ok": True,
        "snapshot_id": snap.get("snapshot_id"),
        "candidate_count": candidate_count,
        "quality": snap.get("quality"),
        "observed_at": snap.get("observed_at"),
    }
    if candidate_count == 0:
        report.notes.append("CANDIDATES snapshot is present but has zero candidates")


def _is_expired(valid_until: Any, now: datetime) -> bool:
    if not valid_until:
        return True
    try:
        return datetime.fromisoformat(str(valid_until).replace("Z", "+00:00")) < now
    except (ValueError, TypeError):
        return True


def _ranking_check(rec: dict[str, Any], now: datetime) -> dict[str, Any]:
    status = rec.get("status")
    complete = status == "COMPLETE"
    is_fixture = (rec.get("context") or {}).get("source_type", "") in _FIXTURE_SOURCES
    expired = _is_expired(rec.get("valid_until"), now)
    model_id = rec.get("model_id", "")
    is_deterministic = model_id == "deterministic" or not model_id
    return {
        "ok": complete and not is_fixture and not expired,
        "status": status,
        "complete": complete,
        "expired": expired,
        "fixture": is_fixture,
        "model_id": model_id or "deterministic",
        "agent_enriched": not is_deterministic,
        "as_of": rec.get("as_of"),
        "valid_until": rec.get("valid_until"),
    }


async def _check_ranking(report: _Report, intel_repo: Any, scope: ReadinessScope) -> None:
    """Today's CandidateRanking intelligence record."""
    rankings = await intel_repo.list(
        skill_name="opportunity-ranking",
        strategy_id=scope.strategy_id,
        environment=scope.environment,
        session_date=scope.session_date,
        exclude_expired=True,
        exclude_fixtures=True,
        exclude_superseded=True,
        limit=1,
    )
    if not rankings:
        report.checks["candidate_ranking"] = {"ok": False}
        report.blockers.append(
            "NO_CANDIDATE_RANKING_TODAY — pipeline has not produced opportunity-ranking for this session"
        )
        return
    rec = rankings[0]
    check = _ranking_check(rec, scope.now)
    report.checks["candidate_ranking"] = check
    if not check["complete"]:
        report.blockers.append(f"RANKING_NOT_COMPLETE: status={check['status']}")
    if check["expired"]:
        report.blockers.append("RANKING_EXPIRED — pipeline must rerun to refresh")
    if check["agent_enriched"]:
        report.notes.append(
            f"Ranking model_id={rec.get('model_id', '')!r} is not deterministic — the agent tier is off the "
            "order path and must not produce rankings; investigate the producer"
        )


async def _check_premarket(report: _Report, intel_repo: Any, scope: ReadinessScope) -> None:
    """Pre-market scan (informational — not a blocker, pipeline is fail-open on missing gap data)."""
    premarket_records = await intel_repo.list(
        skill_name="premarket-scan",
        strategy_id=scope.strategy_id,
        environment=scope.environment,
        session_date=scope.session_date,
        exclude_fixtures=True,
        limit=1,
    )
    if not premarket_records:
        report.checks["premarket_scan"] = {"ok": False, "status": None, "candidate_count": 0}
        report.notes.append(
            "NO_PREMARKET_SCAN today — gap_quality and premarket_vol signals are 0 for all candidates "
            "(pipeline runs in OR-time-only mode; fires 08:00-09:28 ET)"
        )
        return
    pm_rec = premarket_records[0]
    pm_typed = pm_rec.get("typed_output") or {}
    pm_candidates = pm_typed.get("candidates", []) if isinstance(pm_typed, dict) else []
    pm_ok = pm_rec.get("status") == "COMPLETE"
    report.checks["premarket_scan"] = {
        "ok": pm_ok,
        "status": pm_rec.get("status"),
        "candidate_count": len(pm_candidates),
        "as_of": pm_rec.get("as_of"),
    }
    if not pm_ok:
        report.notes.append(
            "PREMARKET_SCAN incomplete — gap_quality and premarket_vol signals may be 0 for all candidates"
        )


def _config_notes(report: _Report) -> None:
    """Pipeline configuration notes (informational — ORB worker config not visible from here)."""
    report.checks["pipeline_config"] = {
        "installation_id": settings.PIPELINE_INSTALLATION_ID,
        "agent_enabled": bool(settings.AGENT_URL),
    }
    report.notes.append(
        "Gate uses the deterministic ranking only — the agent tier "
        f"({'configured' if settings.AGENT_URL else 'not configured'}) is off the order path "
        "(post-close debrief and on-demand advisory analysis)"
    )
    report.notes.append(
        "ORB worker gate status (AUTONOMOUS_APPROVED, Alpaca keys, PostgreSQL) — "
        "check alt-backend GET /api/v1/health/ready"
    )
    report.notes.append(
        "Gate threshold: ALT_AGI_GATE_THRESHOLD=0.5 in ORB worker — "
        "top 50% by contextual_rank are 'approved', bottom 50% are 'doubtful'. "
        "Monitor approved/doubtful split ratio after formula upgrade (v2 weights)."
    )


async def trading_readiness(db: Any, scope: ReadinessScope, pipeline_status: dict[str, Any]) -> dict[str, Any]:
    """The /health/trading-ready body (ready=false with blockers when blocked)."""
    report = _Report()
    db_ok = await db.ready()
    report.checks["db"] = {"ok": db_ok}
    if not db_ok:
        report.blockers.append("DATABASE_UNAVAILABLE")
    _check_pipeline(report, pipeline_status)
    await _check_candidates(report, db, scope)
    intel_repo = IntelligenceRepo(db)
    await _check_ranking(report, intel_repo, scope)
    await _check_premarket(report, intel_repo, scope)
    _config_notes(report)
    ready = len(report.blockers) == 0
    return {
        "ready": ready,
        "verdict": "READY" if ready else ("DOWN" if not db_ok else "BLOCKED"),
        "session_date": scope.session_date,
        "strategy_id": scope.strategy_id,
        "environment": scope.environment,
        "as_of": scope.now.isoformat(),
        "checks": report.checks,
        "blockers": report.blockers,
        "notes": report.notes,
    }
