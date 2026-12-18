""" "Explain my day": the latest VERIFIED session-debrief's per-trade explanations
(GET /v1/session/{session_date}/explanations). Account data only — PAPER_ACTUAL /
LIVE_ACTUAL records of the requested environment, never public records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from alt_agi.contracts.core import SourceType
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_repositories import IntelligenceRepo, SnapshotRepo

ACCOUNT_SOURCE_TYPES = {"paper": SourceType.PAPER_ACTUAL.value, "live": SourceType.LIVE_ACTUAL.value}


@dataclass(frozen=True)
class ExplanationsQuery:
    session_date: str
    strategy_id: str
    environment: str  # paper | live

    @property
    def source_type(self) -> str:
        return ACCOUNT_SOURCE_TYPES[self.environment]


async def _debrief_rows(db: Any, q: ExplanationsQuery) -> list[dict[str, Any]]:
    return await IntelligenceRepo(db).list(
        skill_name="session-debrief",
        strategy_id=q.strategy_id,
        environment=q.environment,
        session_date=q.session_date,
        source_type=q.source_type,
        typed_output_type="AdvisoryAnalysis",
        exclude_expired=False,
        exclude_fixtures=True,
        exclude_superseded=False,
        limit=50,
    )


async def _latest_trade_outcome_id(db: Any, q: ExplanationsQuery) -> str | None:
    latest_to = await SnapshotRepo(db).list(
        snapshot_type="TRADE_OUTCOME",
        source_type=q.source_type,
        strategy_id=q.strategy_id,
        session_date=q.session_date,
        environment=q.environment,
        exclude_fixtures=True,
        limit=1,
    )
    return latest_to[0].get("snapshot_id") if latest_to else None


def _typed(rec: dict[str, Any]) -> dict[str, Any]:
    typed = rec.get("typed_output")
    return typed if isinstance(typed, dict) else {}


def _is_explained_debrief(rec: dict[str, Any], q: ExplanationsQuery) -> bool:
    typed = _typed(rec)
    ctx = rec.get("context") or {}
    return (
        typed.get("analysis_kind") == "SESSION_DEBRIEF"
        and bool(typed.get("trade_explanations"))
        and ctx.get("environment") == q.environment
        and ctx.get("source_type") == q.source_type
    )


def _count_action(explanations: list[Any], action: str) -> int:
    return sum(1 for e in explanations if isinstance(e, dict) and e.get("action") == action)


def _available_body(out: dict[str, Any], rec: dict[str, Any], latest_to_id: str | None) -> dict[str, Any]:
    typed = _typed(rec)
    coverage = typed.get("explanation_coverage") or {"status": "not_assessed"}
    cited_to = coverage.get("trade_outcome_snapshot_id")
    explanations = typed.get("trade_explanations") or []
    return {
        **out,
        "available": True,
        "intelligence_id": rec.get("intelligence_id"),
        "producer_run_id": rec.get("producer_run_id"),
        "run_verified": True,
        "as_of": rec.get("as_of"),
        "summary": rec.get("summary"),
        "coverage": coverage,
        "complete": coverage.get("status") == "complete" and (latest_to_id in (None, cited_to)),
        "trade_outcome": {
            "snapshot_id": cited_to,
            "latest_snapshot_id": latest_to_id,
            "stale": bool(latest_to_id and cited_to and latest_to_id != cited_to),
        },
        "explanations": explanations,
        "entered": _count_action(explanations, "entered"),
        "skipped": _count_action(explanations, "skipped"),
        "limitations": rec.get("limitations") or [],
        "advisory_only": True,
    }


async def session_explanations(db: Any, q: ExplanationsQuery) -> dict[str, Any]:
    """The newest debrief with explanations whose producing agent run is verified, or
    ``available: false`` with the reason."""
    rows = await _debrief_rows(db, q)
    latest_to_id = await _latest_trade_outcome_id(db, q)
    out: dict[str, Any] = {
        "session_date": q.session_date,
        "strategy_id": q.strategy_id,
        "environment": q.environment,
        "available": False,
    }
    runs = AgentRunRepo(db)
    unverified = 0
    for rec in rows:  # newest first
        if not _is_explained_debrief(rec, q):
            continue
        run = await runs.get(rec.get("producer_run_id") or "")
        if not run or not run.get("verified"):
            unverified += 1
            continue
        return _available_body(out, rec, latest_to_id)
    out["reason"] = (
        f"{unverified} session-debrief record(s) with explanations, none from a verified run"
        if unverified
        else "no session-debrief with trade explanations for this date"
    )
    out["trade_outcome"] = {"snapshot_id": None, "latest_snapshot_id": latest_to_id, "stale": False}
    return out
