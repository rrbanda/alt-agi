"""Publish each advisory profile's deterministic check (``ProfileCheck``) for a session.

For every stored advisory profile: load its latest book and open ideas (its account
environment), fetch the public facts its rules need (``services.profile_facts``), evaluate
(``analytics.profile_check``) and publish one ``ProfileCheck`` intelligence record as the
deterministic producer. A re-run on the same day with changed inputs supersedes the earlier
record. ALT-ORB-01 (the gate) is never checked here. Nothing here submits an order.

When (the template's cadence, ``contracts.profile.Cadence``): 16:05 ET for every pot; 08:45 ET the
pre-open check for pots whose cadence has one (intraday templates); and right after a holdings or idea
change for pots whose cadence re-checks on events (``recheck_after_change``, shown on the change card).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from pydantic import ValidationError

from alt_agi.analytics.profile_check import CheckInputs, evaluate
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.journal import ProfileIdea
from alt_agi.contracts.profile import PersonaProfile, cadence_for
from alt_agi.contracts.profile_check import ProfileCheck
from alt_agi.market_calendar import previous_trading_day, session_close_et, session_date_et
from alt_agi.runtime import get_runtime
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
# When a check runs: the 08:45 ET pre-open check, a re-check after a pot change, the 16:05 ET check.
CheckPhase = Literal["pre_open", "event", "post_close"]
_PHASE_LABEL = {"pre_open": "pre-open", "event": "re-check after a change", "post_close": "post-close"}
# Upper bound on one event re-check (its fact fetches are sequential network calls).
RECHECK_TIMEOUT_SECONDS = 20.0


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


def _body(
    profile: PersonaProfile, on: date, typed: dict[str, Any], inputs: list[str], phase: CheckPhase = "post_close"
) -> dict[str, Any]:
    now = datetime.now(UTC)
    c = typed["counts"]
    when = "" if phase == "post_close" else f" {_PHASE_LABEL[phase]}"
    summary = f"{profile.persona} ({profile.strategy_id}) {on.isoformat()}{when}: " + (
        "clean." if typed["clean"] else f"{c['breach']} breach, {c['attention']} attention, {c['unknown']} unknown."
    )
    run = "profile-check" if phase == "post_close" else f"profile-check-{phase.replace('_', '-')}"
    return {
        "intelligence_id": f"profile-check-{profile.strategy_id}-{on.isoformat()}",
        "producer_run_id": f"{run}-{on.isoformat()}",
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
        # nanoseconds: a re-check after a pot change can follow another check within the same second
        body = {**body, "intelligence_id": f"{first}-r{time.time_ns()}", "supersedes_id": prior}
        return (await publish_intelligence(PublishIntelligence(body=body, principal=principal))).intelligence_id


def _blackout_for_today(typed: dict[str, Any], prior: CheckInputs) -> dict[str, Any]:
    """Pre-open: the macro blackout rule looks at the session after the one it is given, so the
    evening check warns about tomorrow. Before the open the prints that matter are today's, so the
    pre-open check evaluates that one rule as of the previous session (= today's prints), with the
    same facts. Every other rule keeps its result for today; counts and clean follow."""
    rule = prior.profile.rule("macro_blackout")
    if rule is None:
        return typed
    only = prior.profile.model_copy(update={"rules": (rule,), "plan": None})  # this one rule, nothing else
    today = evaluate(CheckInputs(only, prior.on, None, [], prior.facts, {}))["results"]
    results: list[dict[str, Any]] = []
    for r in typed["results"]:
        results += today if r["rule"] == "macro_blackout" else [r]
    counts = {s: sum(1 for r in results if r["status"] == s) for s in ("ok", "attention", "breach", "unknown")}
    check = {**typed, "results": results, "counts": counts, "clean": all(r["status"] == "ok" for r in results)}
    return ProfileCheck.model_validate(check).model_dump(mode="json")


def _now() -> datetime:
    """The one clock of the profile checks (session date and the before-the-close test)."""
    return datetime.now(UTC)


def _today() -> date:
    return date.fromisoformat(session_date_et(_now()))


def _blackout_is_today(profile: PersonaProfile, on: date, phase: CheckPhase) -> bool:
    """The pre-open check, and an event re-check of a pre-open pot made before that session's close
    (early-close aware): the prints that matter are today's (otherwise a morning re-check would
    supersede the pre-open warning with tomorrow's)."""
    if phase == "pre_open":
        return True
    if phase != "event" or not cadence_for(profile).pre_open:
        return False
    close = session_close_et(on)
    return close is not None and _now() < close


@dataclass(frozen=True)
class _Evaluated:
    typed: dict[str, Any]
    inputs: list[str]  # the snapshot ids the check read


async def _evaluate(
    profile: PersonaProfile, on: date, providers: FactProviders | None, phase: CheckPhase
) -> _Evaluated:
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
    if _blackout_is_today(profile, on, phase):
        typed = _blackout_for_today(typed, CheckInputs(profile, previous_trading_day(on), book, ideas, facts, members))
    return _Evaluated(typed, book_ids + idea_ids)


async def _publish_check(profile: PersonaProfile, on: date, done: _Evaluated, phase: CheckPhase) -> dict[str, Any]:
    principal = _principal()
    if principal is None:
        return {"strategy_id": profile.strategy_id, "published": False, "reason": "no_deterministic_producer"}
    typed = done.typed
    record_id = await _publish(_body(profile, on, typed, done.inputs, phase), principal)
    return {
        "strategy_id": profile.strategy_id,
        "published": True,
        "intelligence_id": record_id,
        "phase": phase,
        "clean": typed["clean"],
        "counts": typed["counts"],
        "flags": [r for r in typed["results"] if r["status"] != "ok"],
    }


async def check_profile(
    profile: PersonaProfile,
    on: date,
    *,
    providers: FactProviders | None = None,
    publish: bool = True,
    phase: CheckPhase = "post_close",
) -> dict[str, Any]:
    """Evaluate (and publish) one advisory profile's check for session ``on``. Publishing goes through
    the pot's check lock and the overtaken-inputs guard (``_guarded_check``); a dry run does not."""
    if profile.decision_right != "advise":
        return {"strategy_id": profile.strategy_id, "published": False, "reason": "gate_profile"}
    if publish:
        return await _guarded_check(profile.strategy_id, on, _Guard(phase, providers))
    done = await _evaluate(profile, on, providers, phase)
    return {"strategy_id": profile.strategy_id, "published": False, "reason": "dry_run", "check": done.typed}


async def check_strategy(strategy_id: str, on: date | None = None, **kw: Any) -> dict[str, Any]:
    profile = await get_profile(strategy_id)
    if profile is None:
        return {"strategy_id": strategy_id, "published": False, "reason": "no_profile"}
    return await check_profile(profile, on or _today(), **kw)


async def _run_checks(profiles: list[PersonaProfile], day: date, phase: CheckPhase) -> list[dict[str, Any]]:
    """Household profiles last (they read members)."""
    results = []
    for profile in sorted(profiles, key=lambda p: p.rule("household") is not None):
        try:
            results.append(await check_profile(profile, day, phase=phase))
        except Exception:  # one profile's failure must not stop the others (logged with the traceback)
            logger.exception("profile check %s failed", profile.strategy_id)
            results.append({"strategy_id": profile.strategy_id, "published": False, "reason": "error"})
    return results


async def publish_due_checks(on: date | None = None) -> list[dict[str, Any]]:
    """The 16:05 ET job: every advisory profile (a pot whose inputs a change overtook while its check
    ran is skipped — ``reason: superseded`` — the change's own re-check is current)."""
    day = on or _today()
    return await _run_checks(await advisory_profiles(), day, "post_close")


async def publish_pre_open_checks(on: date | None = None) -> list[dict[str, Any]]:
    """The 08:45 ET job: the pre-open check of every advisory profile whose cadence has one (the
    intraday templates). The 16:05 ET check supersedes it later the same day."""
    day = on or _today()
    profiles = [p for p in await advisory_profiles() if cadence_for(p).pre_open]
    return await _run_checks(profiles, day, "pre_open")


def _card_view(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """A stored check as a change card shows it."""
    if row is None:
        return None
    typed = row.get("typed_output") or {}
    flags = [r for r in typed.get("results") or [] if r.get("status") != "ok"]
    return {"check_id": row.get("intelligence_id"), "clean": typed.get("clean"), "counts": typed.get("counts"),
            "flags": flags}  # fmt: skip


def has_event_recheck(profile: PersonaProfile) -> bool:
    return profile.decision_right == "advise" and cadence_for(profile).event_recheck


@dataclass
class RecheckState:
    """One asyncio lock per pot: re-checks of the same pot run one at a time (never nested inside the
    install-wide pot-change lock)."""

    locks: dict[str, asyncio.Lock] = field(default_factory=dict)


def _pot_lock(strategy_id: str) -> asyncio.Lock:
    return get_runtime().slot(RecheckState).locks.setdefault(strategy_id, asyncio.Lock())


async def _inputs_now(profile: PersonaProfile) -> set[str]:
    _, book_ids = await _book(profile)
    _, idea_ids = await _ideas(profile)
    return set(book_ids + idea_ids)


@dataclass
class _Attempt:
    """What a re-check has read so far (the card shows the check before even after a failure)."""

    before: dict[str, Any] | None = None
    before_read: bool = False


@dataclass(frozen=True)
class _Guard:
    phase: CheckPhase
    providers: FactProviders | None = None
    eval_timeout: float | None = None  # event re-checks: bounds the evaluation, never the lock wait
    attempt: _Attempt | None = None  # event re-checks: the check before, for the card


async def _guarded_check(strategy_id: str, on: date, guard: _Guard) -> dict[str, Any]:
    """Every publishing path (08:45 pre-open, 16:05, the admin check, event re-checks): one check of a
    pot at a time under its lock (never nested in the pot-change lock), with the pot as stored now;
    just before publishing, a result whose book / idea inputs a newer change overtook is dropped
    (``reason: superseded``) instead of becoming the current check — the change's own re-check
    follows under this lock."""
    async with _pot_lock(strategy_id):
        profile = await get_profile(strategy_id)
        if profile is None:
            return {"strategy_id": strategy_id, "published": False, "reason": "no_profile"}
        if profile.decision_right != "advise":
            return {"strategy_id": strategy_id, "published": False, "reason": "gate_profile"}
        if guard.attempt is not None:
            guard.attempt.before = _card_view(await latest_check(strategy_id, profile.environment, on))
            guard.attempt.before_read = True
        evaluation = _evaluate(profile, on, guard.providers, guard.phase)
        if guard.eval_timeout is None:
            done = await evaluation
        else:
            done = await asyncio.wait_for(evaluation, guard.eval_timeout)
        if await _inputs_now(profile) != set(done.inputs):
            logger.info("profile check %s (%s) skipped: a newer change overtook its inputs", strategy_id, guard.phase)
            return {"strategy_id": strategy_id, "published": False, "reason": "superseded"}
        return await _publish_check(profile, on, done, guard.phase)


async def _recheck(profile: PersonaProfile, day: date, guard: _Guard) -> dict[str, Any]:
    if not has_event_recheck(profile):
        return {"status": "not_run", "check_id": None, "clean": None, "error": "no event re-check for this pot"}
    out = await _guarded_check(profile.strategy_id, day, guard)
    if out.get("reason") == "superseded":
        return {"status": "superseded", "check_id": None, "clean": None, "error": "superseded by a newer change"}
    if not out.get("published"):
        return {"status": "not_run", "check_id": None, "clean": None, "error": str(out.get("reason"))}
    now = {k: out[k] for k in ("clean", "counts", "flags")}
    return {"status": "done", "check_id": out["intelligence_id"], **now}


_UNKNOWN_BEFORE = {"status": "unknown", "note": "the earlier check could not be read"}


async def recheck_after_change(
    profile: PersonaProfile, timeout_seconds: float | None = None
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """After a holdings or idea change on a pot whose cadence re-checks on events: run its check again
    for today's session through ``_guarded_check`` (one check of a pot at a time, the pot's current
    profile, overtaken results dropped as ``superseded``), its evaluation bounded by ``timeout_seconds``
    (the fact fetches are network calls; waiting for the pot's lock is not bounded), and return (the
    check before, the check now) as the change card shows them. Never raises an error: a failed or
    timed-out re-check is a status on the card (``failed`` / ``timeout``; a timed-out one stored
    nothing, since publishing comes after the bounded evaluation); the change itself was recorded
    before this runs. A cancellation
    propagates."""
    day = _today()
    limit = RECHECK_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    attempt = _Attempt()
    try:
        now = await _recheck(profile, day, _Guard("event", eval_timeout=limit, attempt=attempt))
    except TimeoutError:
        logger.warning("event re-check %s timed out after %.0f s", profile.strategy_id, limit)
        now = {"status": "timeout", "check_id": None, "clean": None, "error": f"re-check took over {limit:g} s"}
    except Exception:  # the change is already stored; the card says the re-check did not run
        logger.exception("event re-check %s failed", profile.strategy_id)
        now = {"status": "failed", "check_id": None, "clean": None, "error": "re-check failed"}
    else:
        return attempt.before, now
    return (attempt.before if attempt.before_read else _UNKNOWN_BEFORE), now
