"""Persons: who owns which pots (profiles and strategies). Admin writes; a person reads their own."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import Field

from alt_agi.api.auth import require_token
from alt_agi.contracts.errors import Forbidden, NotFound, ValidationFailed
from alt_agi.contracts.person import Person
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
