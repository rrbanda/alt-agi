"""Publish an advise profile's deterministic check from snapshots already stored.

The opening-range gate is not published here. A check whose inputs are not stored
is skipped. A tactical rule reads daily closes for its risk ETF; with no closes
the signal is left unpublished.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pydantic import ValidationError

from alt_agi.contracts.profile import ADV_STRATEGY_ID
from alt_agi.market_calendar import session_date_et
from alt_agi.services.intelligence.publish import PublishIntelligence, publish_intelligence
from alt_agi.services.principals import Principal
from alt_agi.contracts.profile import ORB_STRATEGY_ID
from alt_agi.services.profiles import get_profile, list_profiles
from alt_agi.services.provenance import is_deterministic_producer, pipeline_principal_name
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.snapshots import SnapshotRepo

logger = logging.getLogger(__name__)

# Research payloads and the check each one publishes. ShortThesis is the stored
# thesis; the record the skill cites is the cover note.
_CHECK = {
    "PlanCheck": "PlanCheck",
    "ShortThesis": "CoverNote",
    "CoverNote": "CoverNote",
    "TacticalSignal": "TacticalSignal",
    "HouseholdReview": "HouseholdReview",
    "AllocationDrift": "AllocationDrift",
    "FundamentalReview": "FundamentalReview",
    "IncomeReview": "IncomeReview",
    "SessionHazard": "SessionHazard",
    "HoldCalendar": "HoldCalendar",
    "EventExposure": "EventExposure",
    "FuturesSession": "FuturesSession",
    "OptionExposure": "OptionExposure",
    "PremiumCycle": "PremiumCycle",
}

_SUMMARY = {
    "PlanCheck": "Plan check for the stored contribution plan.",
    "CoverNote": "Cover note for the stored short thesis.",
    "TacticalSignal": "Stay-or-rotate signal for the stored tactical rule.",
    "HouseholdReview": "Household review from the stored account checks.",
    "AllocationDrift": "Drift of the book from the stored target weights.",
    "FundamentalReview": "Review of the stored thesis against the recorded dates and marks.",
    "IncomeReview": "Trailing payout against the stored dollars per share.",
    "SessionHazard": "Session hazard from the recorded facts and the book.",
    "HoldCalendar": "Hold calendar from the stored idea and the recorded events.",
    "EventExposure": "Event exposure from the stored card and the book.",
    "FuturesSession": "Futures session from the recorded prints and the book.",
    "OptionExposure": "Long-option exposure from the book and the recorded events.",
    "PremiumCycle": "Short-premium cycle from the book and the recorded events.",
}


def _check_name(evidence_types: tuple[str, ...]) -> str:
    for name in evidence_types:
        mapped = _CHECK.get(name)
        if mapped:
            return mapped
    return ""


def _result(strategy_id: str, **fields: Any) -> dict[str, Any]:
    return {"strategy_id": strategy_id, **fields}


def _principal() -> Principal:
    name = pipeline_principal_name()
    if not is_deterministic_producer(name):
        name = "anonymous-test"
    return Principal(name=name, scopes=frozenset({"write"}))


async def _latest(strategy_id: str, environment: str, snapshot_type: str) -> dict[str, Any] | None:
    rows = await SnapshotRepo(get_duck()).list(
        snapshot_type=snapshot_type,
        strategy_id=strategy_id,
        environment=environment,
        exclude_fixtures=True,
        limit=1,
    )
    return rows[0] if rows else None


async def publish_profile_check(
    strategy_id: str,
    *,
    environment: str,
    on: date,
    bars: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Store one check for this profile. The gate profile returns without a write."""
    profile = await get_profile(strategy_id)
    if profile is None:
        return _result(strategy_id, published=False, reason="no_profile")
    if profile.strategy_id == ORB_STRATEGY_ID:
        return _result(strategy_id, published=False, reason="opening_range_gate")
    evidence = _check_name(profile.evidence_types)
    try:
        built = await _assemble(strategy_id, evidence, environment, on, bars)
    except ValidationError:
        return _result(strategy_id, published=False, reason="inputs_invalid")
    typed = built.get("typed")
    if not isinstance(typed, dict):
        return _result(strategy_id, published=False, reason=str(built.get("reason") or "not_published_here"))
    body = _body(strategy_id, on, evidence, {**built, "typed": typed})
    outcome = await publish_intelligence(PublishIntelligence(body=body, principal=_principal()))
    return _result(
        strategy_id,
        published=True,
        reason="stored",
        intelligence_id=outcome.intelligence_id,
        typed_output_type=evidence,
        clean=typed.get("clean"),
    )


async def publish_due_checks(on: date | None = None) -> list[dict[str, Any]]:
    """Publish every advise profile whose inputs are already stored. The gate is skipped."""
    day = on or date.fromisoformat(session_date_et())
    profiles = sorted(await list_profiles(), key=lambda row: row.strategy_id == ADV_STRATEGY_ID)
    results: list[dict[str, Any]] = []
    for profile in profiles:
        if profile.strategy_id == ORB_STRATEGY_ID:
            continue
        for environment in ("paper", "live"):
            results.append(await _one(profile.strategy_id, environment, day))
    return results


async def _one(strategy_id: str, environment: str, day: date) -> dict[str, Any]:
    try:
        return await publish_profile_check(strategy_id, environment=environment, on=day)
    except Exception:
        logger.exception("profile check %s %s failed", strategy_id, environment)
        return _result(strategy_id, published=False, reason="error", environment=environment)


async def _assemble(
    strategy_id: str,
    evidence: str,
    environment: str,
    on: date,
    bars: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    research = await _latest(strategy_id, environment, "RESEARCH")
    if research is None or not isinstance(research.get("payload"), dict):
        return {"reason": "research_missing"}
    book = await _latest(strategy_id, environment, "EQUITY_BOOK")
    from alt_agi.services.profile_check_build import CheckRequest, build_check  # noqa: PLC0415

    return await build_check(CheckRequest(strategy_id, evidence, environment, on, bars, research, book))


def _body(strategy_id: str, on: date, evidence: str, built: dict[str, Any]) -> dict[str, Any]:
    """The intelligence body; ``built`` = the builder's ``typed`` / ``context`` / ``snapshots``."""
    typed, ctx, snap_ids = built["typed"], built["context"], built["snapshots"]
    now = datetime.now(UTC)
    return {
        "intelligence_id": f"profile-check-{strategy_id}-{on.isoformat()}",
        "producer_run_id": f"profile-check-{on.isoformat()}",
        "skill_name": "profile-check",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": ctx,
        "input_snapshot_ids": snap_ids,
        "as_of": now.isoformat(),
        "valid_until": (now + timedelta(days=7)).isoformat(),
        "status": "COMPLETE",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output_type": evidence,
        "typed_output": typed,
        "summary": _SUMMARY[evidence],
    }
