"""Persons: who owns which pots (profiles and strategies). Admin writes; a person reads their own."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import Field

from alt_agi.api.auth import require_token
from alt_agi.contracts.decision_check import DecisionQuery
from alt_agi.contracts.errors import Forbidden, NotFound, ValidationFailed
from alt_agi.contracts.person import Person
from alt_agi.contracts.pot_change import ChangeKind as ChangeKindQuery
from alt_agi.contracts.pot_change import (
    ConfirmRules,
    DecisionEntry,
    HoldingsChange,
    IdeaChange,
    NoteEntry,
    PotCreate,
    ProfileChange,
    UndoChange,
)
from alt_agi.services import pot_changes
from alt_agi.services.approval_health import approval_health
from alt_agi.services.decision_check import check_decision
from alt_agi.services.habits import habits_report
from alt_agi.services.person_overview import person_overview
from alt_agi.services.persons import get_person, person_for_principal, person_view, save_person
from alt_agi.services.principals import Principal

router = APIRouter(prefix="/v1/persons", tags=["persons"])

PersonPath = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:-]{1,64}$")]


def _admin(principal: Principal | None) -> None:
    if principal is None or not principal.has("admin"):
        raise Forbidden(detail={"error": "ADMIN_REQUIRED", "message": "persons are written by an admin"})


@router.get("/me")
async def get_my_person(_principal: Principal = Depends(require_token)) -> dict:
    """The person the caller's principal acts for, and their pots (404 when none)."""
    person = await person_for_principal(getattr(_principal, "name", None))
    if person is None:
        raise NotFound(detail="no person is mapped to this principal")
    return await person_view(person)


@router.get("/me/decision-check")
async def get_decision_check(
    q: Annotated[DecisionQuery, Query()], _principal: Principal = Depends(require_token)
) -> dict:
    """Before you decide: your pot's rules on the book as it would be after this trade, against
    fetched facts — what it would change. Read-only; not a recommendation."""
    return await check_decision(_principal, q.strategy_id, q.action())


@router.get("/me/habits")
async def get_habits(
    strategy_id: str = Query(..., pattern=r"^[A-Za-z0-9._:-]{1,64}$"),
    window_days: int = Query(21, ge=5, le=63, description="Trading days ending today"),
    _principal: Principal = Depends(require_token),
) -> dict:
    """Targeted feedback from your pot's own records: holding times of winners vs losers, turnover,
    and each rule's results while it was breached vs not. Read-only; not a recommendation."""
    return await habits_report(_principal, strategy_id, window_days)


@router.get("/me/overview")
async def get_my_overview(_principal: Principal = Depends(require_token)) -> dict:
    """All your advisory pots together: combined holdings (a name in several pots), each pot's value, and
    the drawdown trigger you stated next to what your holdings did. Read-only; not a recommendation."""
    return await person_overview(_principal)


@router.get("/me/approvals")
async def get_my_approvals(
    window_days: int = Query(30, ge=1, le=365), _principal: Principal = Depends(require_token)
) -> dict:
    """Approval health: chat actions, explicit cards approved vs declined (or not written), implicit
    entries and undos, and whether every card is being approved (rubber-stamp risk)."""
    return await approval_health(_principal, window_days)


@router.get("/me/changes")
async def get_my_changes(
    limit: int = Query(50, ge=1, le=200),
    kind: ChangeKindQuery | None = Query(None),
    strategy_id: str | None = Query(None, pattern=r"^[A-Za-z0-9._:-]{1,64}$"),
    _principal: Principal = Depends(require_token),
) -> dict:
    """The caller's person's change cards (notes included), newest first."""
    return await pot_changes.my_changes(_principal, limit, kind=kind, strategy_id=strategy_id)


@router.post("/me/changes/pot")
async def post_new_pot(body: PotCreate, _principal: Principal = Depends(require_token)) -> dict:
    """Create an advisory pot you own from an approach on the onboarding menu (explicit tier)."""
    return await pot_changes.create_pot(_principal, body)


@router.post("/me/changes/profile")
async def post_profile_change(body: ProfileChange, _principal: Principal = Depends(require_token)) -> dict:
    """Change rules / the label of an advisory pot you own (explicit tier). Stale ``old`` → 409."""
    return await pot_changes.change_profile(_principal, body)


@router.post("/me/changes/holdings")
async def post_holdings_change(body: HoldingsChange, _principal: Principal = Depends(require_token)) -> dict:
    """Change positions / cash, add fills in your pot's book (explicit tier). Stale ``old`` → 409."""
    return await pot_changes.change_holdings(_principal, body)


@router.post("/me/changes/idea")
async def post_idea_change(body: IdeaChange, _principal: Principal = Depends(require_token)) -> dict:
    """Write, replace or close the idea for one symbol (explicit tier). Stale ``old`` → 409."""
    return await pot_changes.change_idea(_principal, body)


@router.post("/me/changes/decision")
async def post_decision(body: DecisionEntry, _principal: Principal = Depends(require_token)) -> dict:
    """Journal what you did or declined (implicit tier: undo within 24 h)."""
    return await pot_changes.record_decision(_principal, body)


@router.post("/me/changes/confirm")
async def post_confirm_rules(body: ConfirmRules, _principal: Principal = Depends(require_token)) -> dict:
    """Your rules still hold as written: today becomes the pot's rules_confirmed_on (implicit tier)."""
    return await pot_changes.confirm_rules(_principal, body)


@router.post("/me/changes/note")
async def post_note(body: NoteEntry, _principal: Principal = Depends(require_token)) -> dict:
    """A note in your own words on a pot (implicit tier: undo within 24 h)."""
    return await pot_changes.record_note(_principal, body)


@router.post("/me/changes/undo")
async def post_undo(body: UndoChange, _principal: Principal = Depends(require_token)) -> dict:
    """Undo a journal decision within 24 h (its snapshot is quarantined, kept for audit)."""
    return await pot_changes.undo_change(_principal, body)


@router.get("/{person_id}")
async def get_one_person(person_id: PersonPath, _principal: Principal = Depends(require_token)) -> dict:
    """A person and their pots (an admin, or a principal that acts for that person)."""
    person = await get_person(person_id)
    if person is None:
        raise NotFound(detail=f"no person {person_id!r}")
    if not (_principal.has("admin") or _principal.name in person.principals):
        raise Forbidden(detail={"error": "PERSON_FORBIDDEN", "message": "not your person record"})
    return await person_view(person)


@router.put("/{person_id}")
async def put_person(person_id: PersonPath, body: Person, _principal: Principal = Depends(require_token)) -> dict:
    """Create or replace a person (admin)."""
    _admin(_principal)
    if body.person_id != person_id:
        raise ValidationFailed(detail="person_id in the body must match the path")
    created = await save_person(body)
    return {"created": created, **(await person_view(body))}
