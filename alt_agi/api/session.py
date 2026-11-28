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

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query

from alt_agi.api.auth import require_token
from alt_agi.storage.duckdb_database import get_duck, get_generation_registry
from alt_agi.storage.duckdb_repositories import IntelligenceRepo, SnapshotRepo
from alt_agi.pipeline import runner as pipeline_runner

router = APIRouter(prefix="/v1/session", tags=["session"])


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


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
    db = get_duck()
    today = _today_utc()
    now_iso = datetime.now(timezone.utc).isoformat()

    intel_repo = IntelligenceRepo(db)
    snap_repo = SnapshotRepo(db)

    # ── 1. Latest intelligence per skill ──────────────────────────────────────
    skills: dict[str, Any] = {}
    for skill in _SKILL_ORDER:
        rows = await intel_repo.list(
            skill_name=skill,
            strategy_id=strategy_id,
            environment=environment,
            session_date=today,
            exclude_expired=True,
            exclude_fixtures=True,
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

        skills[skill] = entry

    # ── 2. Today's candidate snapshot summary ─────────────────────────────────
    candidate_snaps = await snap_repo.list(
        snapshot_type="CANDIDATES",
        strategy_id=strategy_id,
        session_date=today,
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
    }
