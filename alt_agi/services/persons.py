"""Persons and their pots. Who is speaking is resolved from the authenticated principal."""

from __future__ import annotations

from typing import Any

from alt_agi.contracts.errors import Conflict, ValidationFailed
from alt_agi.contracts.person import Person
from alt_agi.contracts.strategy import STRATEGIES
from alt_agi.services.profiles import list_profiles
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.persons import PersonRepo


async def save_person(person: Person) -> bool:
    """Create or replace a person (True = created). Unknown strategies → 422; a principal already
    acting for another person → 409 (one principal acts for one person)."""
    unknown = sorted(set(person.strategies) - set(STRATEGIES))
    if unknown:
        raise ValidationFailed(detail=f"unknown strategies {unknown}; known: {sorted(STRATEGIES)}")
    for other in await PersonRepo(get_duck()).list_persons():
        clash = sorted(set(other.principals) & set(person.principals))
        if other.person_id != person.person_id and clash:
            raise Conflict(detail=f"principals {clash} already act for person {other.person_id!r}")
    return await PersonRepo(get_duck()).upsert(person)


async def get_person(person_id: str) -> Person | None:
    return await PersonRepo(get_duck()).get(person_id)


async def person_for_principal(principal: str | None) -> Person | None:
    if not principal:
        return None
    return next((p for p in await PersonRepo(get_duck()).list_persons() if principal in p.principals), None)


async def pots(person: Person) -> list[dict[str, Any]]:
    """The person's pots: strategies run for them (autonomous) and profiles they own (advisory)."""
    out: list[dict[str, Any]] = [
        {
            "kind": "autonomous",
            "strategy_id": sid,
            "label": STRATEGIES[sid].name,
            "stage": STRATEGIES[sid].stage,
            "executed_by": STRATEGIES[sid].executed_by,
        }
        for sid in person.strategies
        if sid in STRATEGIES
    ]
    out += [
        {
            "kind": "advisory",
            "strategy_id": p.strategy_id,
            "label": p.label or p.persona,
            "template": p.template,
            "environment": p.environment,
        }
        for p in await list_profiles()
        if p.owner == person.person_id
    ]
    return out


async def person_view(person: Person) -> dict[str, Any]:
    return {"person": person.model_dump(mode="json"), "pots": await pots(person)}
