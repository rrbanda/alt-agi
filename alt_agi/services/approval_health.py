"""Approval health (docs/product/ux-research.md): are the person's approvals still decisions, or
rubber stamps? alt-agi never sees the approve / decline click — Hermes' gate does — but it sees the
outcome of every chat action: a verified run with its change (approved) or a run that ended without
one (declined or not written). Read-only; numbers, not a verdict."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from alt_agi.contracts.errors import NotFound
from alt_agi.contracts.pot_change import TIERS
from alt_agi.services.agent_runs import CHAT_SKILL
from alt_agi.services.persons import person_for_principal
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.person_changes import PersonChangeRepo

# Every explicit card approved over at least this many is the research's warning sign (approve-
# everything rates of 93-97% go with a falling catch rate); a product signal, not the person's rule.
RUBBER_STAMP_MIN_CARDS = 20
_FINISHED = frozenset({"completed", "failed", "timeout", "error", "cancelled", "interrupted", "approval_denied"})


def _since(window_days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=window_days)


def _started(run: dict[str, Any]) -> datetime | None:
    raw = run.get("started_at")
    try:
        return datetime.fromisoformat(str(raw)) if raw else None
    except ValueError:
        return None


async def _runs(principals: set[str], since: datetime) -> list[dict[str, Any]]:
    rows = await AgentRunRepo(get_duck()).list(skill=CHAT_SKILL, limit=1000)
    return [
        r
        for r in rows
        if r.get("requested_by") in principals and (started := _started(r)) is not None and started >= since
    ]


def _outcomes(runs: list[dict[str, Any]], explicit_runs: set[str]) -> dict[str, int]:
    finished = [r for r in runs if r.get("status") in _FINISHED]
    approved = [r for r in finished if r.get("verified") and r["run_id"] in explicit_runs]
    declined = [r for r in finished if not r.get("verified")]
    return {
        "chat_actions": len(runs),
        "explicit_approved": len(approved),
        "declined_or_not_written": len(declined),
        "unfinished": len(runs) - len(finished),
    }


def _card_counts(cards: list[Any]) -> dict[str, int]:
    return {
        "explicit_cards": sum(1 for c in cards if TIERS[c.kind] == "explicit"),
        "implicit_entries": sum(1 for c in cards if TIERS[c.kind] == "implicit" and c.kind != "undo"),
        "undone": sum(1 for c in cards if c.status == "undone"),
    }


async def approval_health(principal: Any, window_days: int) -> dict[str, Any]:
    person = await person_for_principal(getattr(principal, "name", None))
    if person is None:
        raise NotFound(detail="no person is mapped to this principal")
    since = _since(window_days)
    cards = [c for c in await PersonChangeRepo(get_duck()).for_person(person.person_id, 1000) if c.recorded_at >= since]
    explicit_runs = {c.producer_run_id for c in cards if TIERS[c.kind] == "explicit" and c.producer_run_id}
    outcomes = _outcomes(await _runs(set(person.principals), since), explicit_runs)
    decided = outcomes["explicit_approved"] + outcomes["declined_or_not_written"]
    rate = Decimal(outcomes["explicit_approved"]) / decided if decided else None
    return {
        "person_id": person.person_id,
        "window_days": window_days,
        **outcomes,
        "approve_rate": None if rate is None else format(rate.quantize(Decimal("0.01")), "f"),
        **_card_counts(cards),
        # every explicit card approved, over enough cards: fewer, better prompts — not more of them
        "rubber_stamp_risk": rate == 1 and outcomes["explicit_approved"] >= RUBBER_STAMP_MIN_CARDS,
        "notice": "From the outcomes alt-agi records; the approve / decline click itself is in Hermes.",
    }
