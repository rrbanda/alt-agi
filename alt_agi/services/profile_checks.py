"""Publish each advisory profile's deterministic check (``ProfileCheck``) for a session.

For every stored advisory profile: load its latest book and open ideas (its account
environment), fetch the public facts its rules need (``services.profile_facts``), evaluate
(``analytics.profile_check``) and publish one ``ProfileCheck`` intelligence record as the
deterministic producer. A re-run on the same day with changed inputs supersedes the earlier
record. ALT-ORB-01 (the gate) is never checked here. Nothing here submits an order.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pydantic import ValidationError

from alt_agi.analytics.profile_check import CheckInputs, evaluate
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.journal import ProfileIdea
from alt_agi.contracts.profile import PersonaProfile
from alt_agi.market_calendar import session_date_et
from alt_agi.services.intelligence.publish import PublishIntelligence, publish_intelligence
from alt_agi.services.principals import Principal
from alt_agi.services.profile_facts import FactProviders, gather_facts
from alt_agi.services.profiles import advisory_profiles, get_profile
from alt_agi.services.provenance import is_deterministic_producer, pipeline_principal_name
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.common import ConflictError
from alt_agi.storage.repos.intelligence import IntelligenceRepo
from alt_agi.storage.repos.snapshots import SnapshotRepo

logger = logging.getLogger(__name__)

CHECK_SKILL = "profile-check"
CHECK_TYPE = "ProfileCheck"
_SOURCE = {"paper": "PAPER_ACTUAL", "live": "LIVE_ACTUAL"}


def _principal() -> Principal | None:
    """The deterministic producer the checks publish as (never a test identity in a deployment)."""
    name = pipeline_principal_name()
    return Principal(name=name, scopes=frozenset({"write"})) if is_deterministic_producer(name) else None


async def _snapshots(profile: PersonaProfile, snapshot_type: str, limit: int) -> list[dict[str, Any]]:
    return await SnapshotRepo(get_duck()).list(
        snapshot_type=snapshot_type,
        strategy_id=profile.strategy_id,
        environment=profile.environment,
        exclude_fixtures=True,
        limit=limit,
    )


async def _book(profile: PersonaProfile) -> tuple[EquityBook | None, list[str]]:
    rows = await _snapshots(profile, "EQUITY_BOOK", 1)
    if not rows:
        return None, []
    try:
        return EquityBook.model_validate(rows[0]["payload"]), [rows[0]["snapshot_id"]]
    except ValidationError:
        logger.warning(
            "profile check %s: stored book %s does not validate", profile.strategy_id, rows[0]["snapshot_id"]
        )
        return None, []


async def _ideas(profile: PersonaProfile) -> tuple[list[ProfileIdea], list[str]]:
    """The latest record per symbol (a newer idea for a symbol replaces the older one)."""
    latest: dict[str, tuple[ProfileIdea, str]] = {}
    for row in await _snapshots(profile, "PROFILE_IDEA", 200):  # newest recorded first
        try:
            idea = ProfileIdea.model_validate(row["payload"])
        except ValidationError:
            continue
        latest.setdefault(idea.symbol, (idea, row["snapshot_id"]))
    return [i for i, _ in latest.values()], [sid for _, sid in latest.values()]


async def stored_book_and_ideas(profile: PersonaProfile) -> tuple[EquityBook | None, list[ProfileIdea]]:
    """The profile's latest book and its current idea per symbol (what the check reads)."""
    book, _ = await _book(profile)
    ideas, _ = await _ideas(profile)
    return book, ideas


async def latest_check(strategy_id: str, environment: str, on: date) -> dict[str, Any] | None:
    """The current ProfileCheck record of ``strategy_id`` for session ``on`` (supersession applied)."""
    rows = await IntelligenceRepo(get_duck()).list(
        typed_output_type=CHECK_TYPE,
        strategy_id=strategy_id,
        environment=environment,
        session_date=on.isoformat(),
        exclude_expired=False,
        limit=1,
    )
    return rows[0] if rows else None


def _body(profile: PersonaProfile, on: date, typed: dict[str, Any], inputs: list[str]) -> dict[str, Any]:
    now = datetime.now(UTC)
    c = typed["counts"]
    summary = f"{profile.persona} ({profile.strategy_id}) {on.isoformat()}: " + (
        "clean." if typed["clean"] else f"{c['breach']} breach, {c['attention']} attention, {c['unknown']} unknown."
    )
    return {
        "intelligence_id": f"profile-check-{profile.strategy_id}-{on.isoformat()}",
        "producer_run_id": f"profile-check-{on.isoformat()}",
        "skill_name": CHECK_SKILL,
        "skill_version": "2.0.0",
        "model_id": "deterministic",
        "context": {
            "installation_id": "profile-check",
            "environment": profile.environment,
            "account_ref": profile.strategy_id,
            "strategy_id": profile.strategy_id,
            "strategy_version": profile.template,
            "config_digest": "profile-check-v2",
            "data_feed": "public-providers",
            "source_type": _SOURCE[profile.environment],
            "session_date": on.isoformat(),
        },
        "input_snapshot_ids": inputs,
        "as_of": now.isoformat(),
        "valid_until": (now + timedelta(days=7)).isoformat(),
        "status": "COMPLETE",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output_type": CHECK_TYPE,
        "typed_output": typed,
        "summary": summary,
    }


async def _publish(body: dict[str, Any], principal: Principal) -> str:
    try:
        return (await publish_intelligence(PublishIntelligence(body=body, principal=principal))).intelligence_id
    except ConflictError:
        # Same session, changed inputs: supersede the current record.
        first = body["intelligence_id"]
        current = await latest_check(
            body["context"]["strategy_id"],
            body["context"]["environment"],
            date.fromisoformat(body["context"]["session_date"]),
        )
        prior = current["intelligence_id"] if current else first
        body = {**body, "intelligence_id": f"{first}-r{int(time.time())}", "supersedes_id": prior}
        return (await publish_intelligence(PublishIntelligence(body=body, principal=principal))).intelligence_id


async def check_profile(
    profile: PersonaProfile, on: date, *, providers: FactProviders | None = None, publish: bool = True
) -> dict[str, Any]:
    """Evaluate (and publish) one advisory profile's check for session ``on``."""
    if profile.decision_right != "advise":
        return {"strategy_id": profile.strategy_id, "published": False, "reason": "gate_profile"}
    book, book_ids = await _book(profile)
    ideas, idea_ids = await _ideas(profile)
    facts = await gather_facts(profile, book, ideas, on, providers)
    members: dict[str, dict[str, Any] | None] = {}
    household = profile.rule("household")
    if household is not None:
        for member in household.members:  # type: ignore[union-attr]
            row = await latest_check(member, profile.environment, on)
            members[member] = (row or {}).get("typed_output")
    typed = evaluate(CheckInputs(profile, on, book, ideas, facts, members))
    if not publish:
        return {"strategy_id": profile.strategy_id, "published": False, "reason": "dry_run", "check": typed}
    principal = _principal()
    if principal is None:
        return {"strategy_id": profile.strategy_id, "published": False, "reason": "no_deterministic_producer"}
    record_id = await _publish(_body(profile, on, typed, book_ids + idea_ids), principal)
    return {
        "strategy_id": profile.strategy_id,
        "published": True,
        "intelligence_id": record_id,
        "clean": typed["clean"],
        "counts": typed["counts"],
    }


async def check_strategy(strategy_id: str, on: date | None = None, **kw: Any) -> dict[str, Any]:
    profile = await get_profile(strategy_id)
    if profile is None:
        return {"strategy_id": strategy_id, "published": False, "reason": "no_profile"}
    return await check_profile(profile, on or date.fromisoformat(session_date_et()), **kw)


async def publish_due_checks(on: date | None = None) -> list[dict[str, Any]]:
    """The 16:05 ET job: every advisory profile; household profiles last (they read members)."""
    day = on or date.fromisoformat(session_date_et())
    profiles = sorted(await advisory_profiles(), key=lambda p: p.rule("household") is not None)
    results = []
    for profile in profiles:
        try:
            results.append(await check_profile(profile, day))
        except Exception:  # one profile's failure must not stop the others (logged with the traceback)
            logger.exception("profile check %s failed", profile.strategy_id)
            results.append({"strategy_id": profile.strategy_id, "published": False, "reason": "error"})
    return results
