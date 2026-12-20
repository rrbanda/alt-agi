"""Validate profile ideas, decisions and outcomes; score outcomes.

The snapshot row stores the client's link. P&L is computed from the book on read,
so a client field cannot supply it. ALT-ORB-01 is refused: that profile keeps
SIGNALS, DECISION and TRADE_OUTCOME. This module does not call a broker.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from alt_agi.analytics.profile_outcome import profile_verdict, score_payloads
from alt_agi.contracts.core import SnapshotType
from alt_agi.contracts.journal import ProfileDecision, ProfileIdea, ProfileOutcomeLink
from alt_agi.contracts.profile import ORB_STRATEGY_ID
from alt_agi.market_calendar import session_date_et
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.snapshots import SnapshotRepo

PROFILE_DECISION = SnapshotType.PROFILE_DECISION.value
PROFILE_OUTCOME = SnapshotType.PROFILE_OUTCOME.value
PROFILE_IDEA = SnapshotType.PROFILE_IDEA.value
_MODELS: dict[str, type[ProfileDecision] | type[ProfileOutcomeLink] | type[ProfileIdea]] = {
    PROFILE_DECISION: ProfileDecision,
    PROFILE_OUTCOME: ProfileOutcomeLink,
    PROFILE_IDEA: ProfileIdea,
}
_ACCOUNT = frozenset({"PAPER_ACTUAL", "LIVE_ACTUAL"})
_ORB = f"ALT-ORB-01 records its decisions and outcomes as SIGNALS, DECISION and TRADE_OUTCOME ({ORB_STRATEGY_ID})"


def _ctx(body: dict[str, Any]) -> dict[str, Any]:
    raw = body.get("context")
    return raw if isinstance(raw, dict) else {}


def _model_errors(
    model: type[ProfileDecision] | type[ProfileOutcomeLink] | type[ProfileIdea], payload: dict[str, Any]
) -> list[str]:
    try:
        model.model_validate(payload)
    except ValidationError as exc:
        out = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err["loc"])
            out.append(f"payload.{loc}: {err['msg']}" if loc else f"payload: {err['msg']}")
        return out
    return []


def profile_record_errors(body: dict[str, Any]) -> list[str]:
    """422 texts for a profile idea, decision or outcome. Empty for every other snapshot type."""
    kind = body.get("snapshot_type")
    if kind not in _MODELS:
        return []
    errors: list[str] = []
    ctx = _ctx(body)
    if ctx.get("strategy_id") == ORB_STRATEGY_ID:
        errors.append(_ORB)
    if ctx.get("source_type") not in _ACCOUNT:
        errors.append(f"{kind} is an account observation: context.source_type must be PAPER_ACTUAL or LIVE_ACTUAL")
    payload = body.get("payload")
    if not isinstance(payload, dict):
        errors.append(f"{kind} payload must be an object")
        return errors
    return errors + _model_errors(_MODELS[kind], payload)


def _same_account(outcome: dict[str, Any], other: dict[str, Any]) -> bool:
    left, right = _ctx(outcome), _ctx(other)
    return (
        left.get("strategy_id") == right.get("strategy_id")
        and left.get("environment") == right.get("environment")
        and left.get("source_type") == right.get("source_type")
        and left.get("account_ref") == right.get("account_ref")
    )


async def reference_errors(body: dict[str, Any]) -> list[str]:
    """The outcome's decision and book must already be stored for this account."""
    if body.get("snapshot_type") != PROFILE_OUTCOME or profile_record_errors(body):
        return []
    payload = body["payload"]
    repo = SnapshotRepo(get_duck())
    decision = await repo.get_by_id(payload["decision_snapshot_id"])
    book = await repo.get_by_id(payload["book_snapshot_id"])
    errors: list[str] = []
    if decision is None or decision.get("snapshot_type") != PROFILE_DECISION:
        errors.append("PROFILE_OUTCOME decision_snapshot_id was not found")
    elif not _same_account(body, decision):
        errors.append("PROFILE_OUTCOME decision must be the same account as this snapshot")
    if book is None or book.get("snapshot_type") != SnapshotType.EQUITY_BOOK.value:
        errors.append("PROFILE_OUTCOME book_snapshot_id was not found")
    elif not _same_account(body, book):
        errors.append("PROFILE_OUTCOME book must be the same account as this snapshot")
    return errors


async def attach_outcome(row: dict[str, Any], claimed: set[str] | None = None) -> dict[str, Any]:
    """Add the computed outcome to a PROFILE_OUTCOME row. Other rows are unchanged."""
    if row.get("snapshot_type") != PROFILE_OUTCOME:
        return row
    raw_link = row.get("payload")
    link = raw_link if isinstance(raw_link, dict) else {}
    repo = SnapshotRepo(get_duck())
    decision = await repo.get_by_id(str(link.get("decision_snapshot_id") or ""))
    book = await repo.get_by_id(str(link.get("book_snapshot_id") or ""))
    scored = score_payloads(
        (decision or {}).get("payload"),
        (book or {}).get("payload"),
        link,
        claimed,
    )
    return {**row, "outcome": scored}


async def profile_outcome_report(environments: set[str] | frozenset[str] | None) -> list[dict[str, Any]]:
    """One verdict per non-ORB strategy that has outcome links visible to the caller."""
    envs = ["paper", "live"] if environments is None else sorted(environments & {"paper", "live"})
    grouped: dict[str, list[dict[str, Any]]] = {}
    repo = SnapshotRepo(get_duck())
    for env in envs:
        rows = await repo.list(snapshot_type=PROFILE_OUTCOME, environment=env, exclude_fixtures=True, limit=200)
        for row in rows:
            strategy = _ctx(row).get("strategy_id")
            if not strategy or strategy == ORB_STRATEGY_ID:
                continue
            grouped.setdefault(str(strategy), []).append(row)
    today = session_date_et()
    reports: list[dict[str, Any]] = []
    for strategy, items in sorted(grouped.items()):
        claimed: set[str] = set()
        ordered = sorted(items, key=lambda row: str(row.get("recorded_at") or row.get("snapshot_id") or ""))
        scored = [await attach_outcome(row, claimed) for row in ordered]
        reports.append({"strategy_id": strategy, **profile_verdict([row["outcome"] for row in scored], today=today)})
    return reports
