"""A person changes one of their own pots: diff cards with server-verified ``old`` values.

Who: the person the authenticated principal acts for (``services.persons``), on an advisory
profile that person owns — never ALT-ORB-01 or any builtin. An agent principal may write only as a
chat principal inside its active ``chat-action`` run for that pot; the human approval of explicit
changes happens in Hermes (the untrusted chat write server), not here. Stale ``old`` → 409 with the
current value, so a fresh card is shown. Every change lands in ``person_changes``.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import TypeAdapter, ValidationError

from alt_agi.analytics.rule_words import unspoken_numbers
from alt_agi.contracts.book import BookPosition, EquityBook
from alt_agi.contracts.errors import Conflict, Forbidden, NotFound, ValidationFailed
from alt_agi.contracts.journal import ProfileIdea
from alt_agi.contracts.person import Person
from alt_agi.contracts.pot_change import (
    TIERS,
    UNDO_HOURS,
    UNDOABLE,
    ChangeCard,
    ConfirmRules,
    DecisionEntry,
    DiffLine,
    HoldingsChange,
    IdeaChange,
    NoteEntry,
    PositionChange,
    PositionState,
    PotCreate,
    ProfileChange,
    RuleChange,
    UndoChange,
)
from alt_agi.contracts.approach_menu import approaches
from alt_agi.contracts.profile import PersonaProfile, Rule, profile_from_template
from alt_agi.market_calendar import session_date_et
from alt_agi.runtime import get_runtime
from alt_agi.services.agent_runs import CHAT_SKILL, current_run, is_chat_principal
from alt_agi.services.persons import person_for_principal
from alt_agi.services.principals import enforce_record_access
from alt_agi.services.profile_checks import has_event_recheck, recheck_after_change
from alt_agi.services.profiles import get_profile, save_profile
from alt_agi.services.provenance import is_agent_principal
from alt_agi.services.quarantine import QuarantineSnapshot, quarantine_snapshot
from alt_agi.services.snapshots import snapshot_row, validate_snapshot
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.person_changes import PersonChangeRepo
from alt_agi.storage.repos.snapshots import SnapshotRepo

_RULE = TypeAdapter(Rule)
_SOURCE = {"paper": "PAPER_ACTUAL", "live": "LIVE_ACTUAL"}


@dataclass
class PotChangeState:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # stale check + write, one at a time


@dataclass(frozen=True)
class Writer:
    """Who is changing which pot."""

    principal: str
    person: Person
    profile: PersonaProfile
    run_id: str | None


def _now() -> datetime:
    return datetime.now(UTC)


def _refuse(code: str, message: str) -> Forbidden:
    return Forbidden(detail={"error": code, "message": message})


def _agent_run(name: str, strategy_id: str | None) -> str:
    """The chat-action run an agent pot change is attributed to (else 403 / 422). ``None`` = a new
    pot (no scope to match yet)."""
    run = current_run(name) if is_chat_principal(name) else None
    if run is None or run.skill != CHAT_SKILL:
        raise _refuse("AGENT_WRITE_FORBIDDEN", "an agent changes a pot only inside an active chat-action run")
    if strategy_id is not None and run.strategy_id != strategy_id:
        msg = f"the chat run is for {run.strategy_id!r}, not {strategy_id!r}"
        msg += " (begin_run chat-action with subject=<that strategy_id>)"
        raise ValidationFailed(detail=msg)
    return run.run_id


async def _writer(principal: Any, strategy_id: str) -> Writer:
    name = getattr(principal, "name", None) or ""
    run_id = _agent_run(name, strategy_id) if is_agent_principal(name) else None
    person, profile = await _owner_and_pot(name, strategy_id)
    enforce_record_access(principal, _SOURCE.get(profile.environment), profile.environment)
    return Writer(name, person, profile, run_id)


async def owned_pot(principal_name: str, strategy_id: str) -> PersonaProfile:
    """The advisory pot ``strategy_id`` of the person ``principal_name`` acts for (a chat run's
    scope); 403 / 404 otherwise."""
    return (await _owner_and_pot(principal_name, strategy_id))[1]


async def _owner_and_pot(principal_name: str, strategy_id: str) -> tuple[Person, PersonaProfile]:
    person = await person_for_principal(principal_name)
    if person is None:
        raise _refuse("PERSON_UNMAPPED", f"no person is mapped to principal {principal_name!r}")
    profile = await get_profile(strategy_id)
    if profile is None:
        raise NotFound(detail=f"no profile {strategy_id!r}")
    if profile.builtin or profile.decision_right != "advise" or profile.owner != person.person_id:
        raise _refuse("POT_FORBIDDEN", f"{strategy_id} is not an advisory pot of {person.person_id}")
    return person, profile


async def pot_for_read(principal: Any, strategy_id: str) -> PersonaProfile:
    """A pot read by its owner, or by an agent inside its active run scoped to that pot (a scheduled
    profile run — the cron principal acts for no person); 403 / 404 otherwise."""
    name = getattr(principal, "name", None) or ""
    if not is_agent_principal(name):
        return await owned_pot(name, strategy_id)
    run = current_run(name)
    profile = await get_profile(strategy_id)
    if run is None or run.strategy_id != strategy_id or profile is None or profile.decision_right != "advise":
        raise _refuse("POT_FORBIDDEN", f"an agent reads {strategy_id} only inside a run for that pot")
    return profile


def _stale(what: str, key: str | None, current: Any) -> Conflict:
    label = f"{what} {key}" if key else what
    return Conflict(
        detail={
            "error": "STALE_CHANGE",
            "message": f"{label}: old is not what is stored now — re-read and show a fresh card",
            "current": current,
        }
    )


# ── snapshots ────────────────────────────────────────────────────────────────


async def _latest(w: Writer, snapshot_type: str, limit: int = 1) -> list[dict[str, Any]]:
    return await SnapshotRepo(get_duck()).list(
        snapshot_type=snapshot_type,
        strategy_id=w.profile.strategy_id,
        environment=w.profile.environment,
        exclude_fixtures=True,
        limit=limit,
    )


async def _write_snapshot(w: Writer, change_id: str, snapshot_type: str, payload: dict[str, Any]) -> str:
    now = _now().isoformat()
    body = {
        "snapshot_id": f"{snapshot_type.lower()}-{change_id}",
        "snapshot_type": snapshot_type,
        "context": {
            "installation_id": f"person:{w.person.person_id}",
            "environment": w.profile.environment,
            "account_ref": w.profile.strategy_id,
            "strategy_id": w.profile.strategy_id,
            "strategy_version": "1",
            "config_digest": "person-change",
            "data_feed": "person",
            "source_type": _SOURCE[w.profile.environment],
            "session_date": session_date_et(),
        },
        "observed_at": now,
        "available_at": now,
        "quality": "COMPLETE",
        "source_ref": f"person-change:{change_id}",
        "payload": payload,
    }
    errors = validate_snapshot(body)
    if errors:
        raise ValidationFailed(detail={"errors": errors})
    row = snapshot_row(body)
    row["produced_by"] = w.principal
    await SnapshotRepo(get_duck()).insert(row)
    return str(body["snapshot_id"])


async def _record(w: Writer, change_id: str, kind: str, diff: list[DiffLine], where: tuple[str, str | None]) -> dict:
    """``where`` = (applied_ref, source_message)."""
    applied, src = where
    now = _now()
    card = ChangeCard(
        change_id=change_id,
        kind=kind,  # type: ignore[arg-type]
        tier=TIERS[kind],  # type: ignore[arg-type]
        person_id=w.person.person_id,
        strategy_id=w.profile.strategy_id,
        pot_label=w.profile.label or w.profile.persona,
        diff=diff,
        applied_ref=applied,
        source_message=src,
        requested_by=w.principal,
        producer_run_id=w.run_id,
        recorded_at=now,
        undo_until=now + timedelta(hours=UNDO_HOURS) if kind in UNDOABLE else None,
    )
    await PersonChangeRepo(get_duck()).insert(card)
    return card.model_dump(mode="json")


def _new_id() -> str:
    return f"chg_{uuid.uuid4().hex[:20]}"


def _lock() -> asyncio.Lock:
    return get_runtime().slot(PotChangeState).lock


# ── profile rules ────────────────────────────────────────────────────────────


def _rule_json(kind: str, value: dict[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    try:
        return _RULE.validate_python({**value, "kind": kind}).model_dump(mode="json")
    except ValidationError as exc:
        raise ValidationFailed(detail=f"rule {kind}: {exc.errors()[0]['msg']}") from None


def _apply_rule(rules: dict[str, dict[str, Any]], change: RuleChange) -> DiffLine:
    current = rules.get(change.kind)
    if _rule_json(change.kind, change.old) != current:
        raise _stale("rule", change.kind, current)
    new = _rule_json(change.kind, change.new)
    if new is None:
        rules.pop(change.kind, None)
    else:
        rules[change.kind] = new
    return DiffLine(field=f"rule:{change.kind}", old=current, new=new)


def require_spoken(run_id: str | None, rules: list[dict[str, Any]], words: str | None) -> None:
    """An agent-drafted rule may only carry numbers the person wrote (source_message) — 422 otherwise.
    A person writing through their own UI login is not checked: the numbers are theirs."""
    if run_id is None:
        return
    unspoken = unspoken_numbers(rules, words)
    if unspoken:
        raise ValidationFailed(
            detail={
                "error": "THRESHOLD_NOT_STATED",
                "message": "every number in a rule must be the person's own: ask them, then quote their words",
                "numbers": unspoken,
            }
        )


def _plan_numbers(plan: Any) -> dict[str, Any]:
    """The plan's thresholds (the window counts only when a trigger is set)."""
    if plan is None or plan.drawdown_trigger_pct is None:
        return {}
    return {"trigger": str(plan.drawdown_trigger_pct), "window": str(plan.drawdown_window_sessions)}


def _label_and_plan(w: Writer, req: ProfileChange, updates: dict[str, Any]) -> list[DiffLine]:
    diff = []
    if req.label is not None:
        if req.label.old != w.profile.label:
            raise _stale("label", None, w.profile.label)
        updates["label"] = req.label.new
        diff.append(DiffLine(field="label", old=w.profile.label, new=req.label.new))
    if req.plan is not None:
        require_spoken(w.run_id, [_plan_numbers(req.plan.new)], req.source_message)
        if req.plan.old != w.profile.plan:
            raise _stale("plan", None, None if w.profile.plan is None else w.profile.plan.model_dump(mode="json"))
        updates["plan"] = req.plan.new
        old = None if w.profile.plan is None else w.profile.plan.model_dump(mode="json")
        diff.append(DiffLine(field="plan", old=old, new=req.plan.new.model_dump(mode="json")))
    return diff


async def change_profile(principal: Any, req: ProfileChange) -> dict[str, Any]:
    async with _lock():
        w = await _writer(principal, req.strategy_id)
        rules: dict[str, dict[str, Any]] = {str(r.kind): r.model_dump(mode="json") for r in w.profile.rules}
        diff = [_apply_rule(rules, c) for c in req.rules]
        require_spoken(w.run_id, [d.new for d in diff if isinstance(d.new, dict)], req.source_message)
        updates: dict[str, Any] = {"rules": list(rules.values())}
        if req.rules:
            updates["rules_confirmed_on"] = date.fromisoformat(session_date_et())
        diff += _label_and_plan(w, req, updates)
        try:
            profile = PersonaProfile.model_validate({**w.profile.model_dump(), **updates})
        except ValidationError as exc:
            raise ValidationFailed(detail=f"profile: {exc.errors()[0]['msg']}") from None
        await save_profile(profile)
        change_id = _new_id()
        return await _record(w, change_id, "profile", diff, (f"profile:{profile.strategy_id}", req.source_message))


# ── a new pot (onboarding) ───────────────────────────────────────────────────


def _mint_strategy_id(person_id: str, label: str) -> str:
    slug = re.sub(r"[^A-Z0-9]+", "-", label.upper()).strip("-") or "POT"
    return f"{person_id.upper()}-{slug}"[:64].rstrip("-")


def _validated_rules(rules: list[dict[str, Any]]) -> tuple[Any, ...]:
    try:
        return tuple(_RULE.validate_python(r) for r in rules)
    except ValidationError as exc:
        raise ValidationFailed(detail=f"rules: {exc.errors()[0]['msg']}") from None


async def create_pot(principal: Any, req: PotCreate) -> dict[str, Any]:
    """A new advisory pot owned by the caller's person (paper environment), from the approach menu."""
    name = getattr(principal, "name", None) or ""
    run_id = _agent_run(name, None) if is_agent_principal(name) else None
    person = await person_for_principal(name)
    if person is None:
        raise _refuse("PERSON_UNMAPPED", "no person is mapped to this principal")
    if req.template not in {a.approach_id for a in approaches() if a.mode == "advisory"}:
        raise ValidationFailed(detail=f"template {req.template!r} is not an advisory approach on the menu")
    rules = _validated_rules(req.rules)
    require_spoken(run_id, [r.model_dump(mode="json") for r in rules] + [_plan_numbers(req.plan)], req.source_message)
    enforce_record_access(principal, _SOURCE["paper"], "paper")
    sid = _mint_strategy_id(person.person_id, req.label)
    async with _lock():
        if await get_profile(sid) is not None:
            raise Conflict(detail=f"a pot {sid!r} already exists — choose another label")
        base = profile_from_template(sid, req.template, rules, "paper")
        profile = PersonaProfile.model_validate(
            {
                **base.model_dump(),
                "owner": person.person_id,
                "label": req.label,
                "plan": req.plan,
                "rules_confirmed_on": date.fromisoformat(session_date_et()),
            }
        )
        await save_profile(profile)
        w = Writer(name, person, profile, run_id)
        diff = [DiffLine(field="pot", new={"strategy_id": sid, "template": req.template, "label": req.label})]
        diff += [DiffLine(field=f"rule:{r.kind}", new=r.model_dump(mode="json")) for r in profile.rules]
        if profile.plan is not None:
            diff.append(DiffLine(field="plan", new=profile.plan.model_dump(mode="json")))
        return await _record(w, _new_id(), "pot", diff, (f"profile:{sid}", req.source_message))


# ── event re-check (the pot's cadence) ───────────────────────────────────────


# The change is recorded under the pot-change lock with a pending ``check`` line; the re-check runs
# after the lock is released (bounded, it fetches public facts), so a slow provider never holds up
# anyone else's change. The stored card keeps ``pending`` (the ledger has no card update); the result
# is the pot's ProfileCheck for the session and is returned on the card the person sees.
_PENDING = {"status": "pending", "note": "the re-check result is the pot's ProfileCheck for this session"}


def _pending_check(w: Writer) -> list[DiffLine]:
    return [DiffLine(field="check", new=_PENDING)] if has_event_recheck(w.profile) else []


async def _with_recheck(w: Writer, card: dict[str, Any]) -> dict[str, Any]:
    """Outside the lock: run the pot's check again and put the result on the returned card's ``check``
    line (the check before → the check now, e.g. a reported fill that reaches the loss limit)."""
    if not any(d["field"] == "check" for d in card["diff"]):
        return card
    before, now = await recheck_after_change(w.profile)
    line = DiffLine(field="check", old=before, new=now).model_dump(mode="json")
    return {**card, "diff": [line if d["field"] == "check" else d for d in card["diff"]]}


# ── holdings ─────────────────────────────────────────────────────────────────


async def _current_book(w: Writer) -> EquityBook:
    rows = await _latest(w, "EQUITY_BOOK")
    return EquityBook.model_validate(rows[0]["payload"]) if rows else EquityBook(cash=Decimal(0))


def _dump(state: PositionState | None) -> dict[str, Any] | None:
    return None if state is None else state.model_dump(mode="json")


def _apply_position(positions: list[BookPosition], change: PositionChange) -> DiffLine:
    i = next((n for n, p in enumerate(positions) if p.symbol == change.symbol and p.contract is None), None)
    current = positions[i] if i is not None else None
    held = None if current is None else PositionState(quantity=current.quantity, side=current.side)
    if held != change.old:
        raise _stale("position", change.symbol, _dump(held))
    if i is not None and change.new is None:
        positions.pop(i)
    elif i is not None and change.new is not None:
        positions[i] = BookPosition.model_validate({**positions[i].model_dump(), **change.new.model_dump()})
    elif change.new is not None:
        positions.append(BookPosition(symbol=change.symbol, **change.new.model_dump()))
    return DiffLine(field=f"position:{change.symbol}", old=_dump(change.old), new=_dump(change.new))


async def change_holdings(principal: Any, req: HoldingsChange) -> dict[str, Any]:
    async with _lock():
        w = await _writer(principal, req.strategy_id)
        book = await _current_book(w)
        positions = list(book.positions)
        diff = [_apply_position(positions, c) for c in req.positions]
        cash = book.cash
        if req.cash is not None:
            if req.cash.old != book.cash:
                raise _stale("cash", None, str(book.cash))
            cash = req.cash.new
            diff.append(DiffLine(field="cash", old=str(book.cash), new=str(cash)))
        known = {f.fill_id for f in book.fills}
        if dup := sorted(known & {f.fill_id for f in req.fills_added}):
            raise ValidationFailed(detail=f"fills already in the book: {dup}")
        diff += [DiffLine(field=f"fill:{f.fill_id}", new=f.model_dump(mode="json")) for f in req.fills_added]
        new_book = book.model_copy(
            update={"cash": cash, "positions": positions, "fills": [*book.fills, *req.fills_added]}
        )
        payload = EquityBook.model_validate(new_book.model_dump()).model_dump(mode="json")
        change_id = _new_id()
        sid = await _write_snapshot(w, change_id, "EQUITY_BOOK", payload)
        card = await _record(w, change_id, "holdings", diff + _pending_check(w), (sid, req.source_message))
    return await _with_recheck(w, card)


# ── ideas and decisions ──────────────────────────────────────────────────────


async def _current_idea(w: Writer, symbol: str) -> ProfileIdea | None:
    for row in await _latest(w, "PROFILE_IDEA", 200):  # newest recorded first
        try:
            idea = ProfileIdea.model_validate(row["payload"])
        except ValidationError:
            continue
        if idea.symbol == symbol:
            return idea
    return None


async def change_idea(principal: Any, req: IdeaChange) -> dict[str, Any]:
    async with _lock():
        w = await _writer(principal, req.strategy_id)
        current = await _current_idea(w, req.symbol)
        if req.old != current:
            raise _stale("idea", req.symbol, None if current is None else current.model_dump(mode="json"))
        change_id = _new_id()
        sid = await _write_snapshot(w, change_id, "PROFILE_IDEA", req.new.model_dump(mode="json"))
        old = None if current is None else current.model_dump(mode="json")
        diff = [DiffLine(field=f"idea:{req.symbol}", old=old, new=req.new.model_dump(mode="json"))]
        card = await _record(w, change_id, "idea", diff + _pending_check(w), (sid, req.source_message))
    return await _with_recheck(w, card)


async def record_decision(principal: Any, req: DecisionEntry) -> dict[str, Any]:
    async with _lock():
        w = await _writer(principal, req.strategy_id)
        change_id = _new_id()
        sid = await _write_snapshot(w, change_id, "PROFILE_DECISION", req.decision.model_dump(mode="json"))
        diff = [DiffLine(field=f"decision:{req.decision.symbol}", new=req.decision.model_dump(mode="json"))]
        return await _record(w, change_id, "decision", diff, (sid, req.source_message))


async def confirm_rules(principal: Any, req: ConfirmRules) -> dict[str, Any]:
    """The person re-confirms their rules as written: today becomes rules_confirmed_on."""
    async with _lock():
        w = await _writer(principal, req.strategy_id)
        today = date.fromisoformat(session_date_et())
        await save_profile(w.profile.model_copy(update={"rules_confirmed_on": today}))
        old = w.profile.rules_confirmed_on.isoformat() if w.profile.rules_confirmed_on else None
        diff = [DiffLine(field="rules_confirmed_on", old=old, new=today.isoformat())]
        return await _record(w, _new_id(), "confirm", diff, (f"profile:{req.strategy_id}", req.source_message))


async def record_note(principal: Any, req: NoteEntry) -> dict[str, Any]:
    async with _lock():
        w = await _writer(principal, req.strategy_id)
        note = req.model_dump(mode="json", include={"text", "tags", "symbol"}, exclude_none=True)
        diff = [DiffLine(field=f"note:{req.symbol}" if req.symbol else "note", new=note)]
        return await _record(w, _new_id(), "note", diff, ("journal", req.source_message))


async def undo_change(principal: Any, req: UndoChange) -> dict[str, Any]:
    """Undo a journal entry within UNDO_HOURS: a decision's snapshot is quarantined (excluded from every
    read, kept for audit); a note is marked undone. Explicit changes are reverted with a new explicit change."""
    repo = PersonChangeRepo(get_duck())
    async with _lock():
        target = await repo.get(req.change_id)
        if target is None:
            raise NotFound(detail=f"no change {req.change_id!r}")
        w = await _writer(principal, target.strategy_id)
        if target.person_id != w.person.person_id:
            raise _refuse("POT_FORBIDDEN", "not your change")
        if target.kind not in UNDOABLE or target.status != "applied":
            raise Conflict(detail=f"only an applied journal entry can be undone ({target.kind}, {target.status})")
        if target.undo_until is not None and _now() > target.undo_until:
            raise Conflict(detail=f"the undo window ({UNDO_HOURS} h) has passed")
        if target.kind == "decision":
            reason = f"undone by {w.person.person_id}"
            await quarantine_snapshot(QuarantineSnapshot(target.applied_ref, reason, target.change_id, _now))
        await repo.mark_undone(target.change_id, _now())
        diff = [DiffLine(field=f"change:{target.change_id}", old="applied", new="undone")]
        return await _record(w, _new_id(), "undo", diff, (target.change_id, None))


async def my_changes(
    principal: Any, limit: int = 50, *, kind: str | None = None, strategy_id: str | None = None
) -> dict[str, Any]:
    person = await person_for_principal(getattr(principal, "name", None))
    if person is None:
        raise NotFound(detail="no person is mapped to this principal")
    cards = await PersonChangeRepo(get_duck()).for_person(person.person_id, 500 if kind or strategy_id else limit)
    picked = [
        c for c in cards if (kind is None or c.kind == kind) and (strategy_id is None or c.strategy_id == strategy_id)
    ]
    return {"person_id": person.person_id, "changes": [c.model_dump(mode="json") for c in picked[:limit]]}


async def change_ids_for_run(run_id: str) -> list[str]:
    return await PersonChangeRepo(get_duck()).ids_for_run(run_id)
