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


def owner_from_settings() -> Person | None:
    """The install owner's person record as configured (OWNER_* settings), or None."""
    from alt_agi.config import settings  # noqa: PLC0415

    if not settings.OWNER_PERSON_ID:
        return None
    split = lambda raw: tuple(n.strip() for n in (raw or "").split(",") if n.strip())  # noqa: E731
    return Person.model_validate(
        {
            "person_id": settings.OWNER_PERSON_ID,
            "display_name": settings.OWNER_DISPLAY_NAME or settings.OWNER_PERSON_ID,
            "principals": split(settings.OWNER_PRINCIPALS),
            "strategies": split(settings.OWNER_STRATEGIES),
            "mattermost_user_ids": split(settings.OWNER_MATTERMOST_USER_IDS),
        }
    )


async def ensure_owner() -> str | None:
    """At start: create or update the install owner's record from settings (settings are the truth
    for a single-owner install). Returns "created" / "updated" / "unchanged", or None (no owner)."""
    owner = owner_from_settings()
    if owner is None:
        return None
    current = await get_person(owner.person_id)
    keys = ("display_name", "principals", "strategies", "mattermost_user_ids")
    if current is not None and all(getattr(current, k) == getattr(owner, k) for k in keys):
        return "unchanged"
    return "created" if await save_person(owner) else "updated"


_CONFINED = ("EXPERIMENT_RUNNER", "EXPERIMENT_PROMOTER", "ISSUE_FILER", "MONITORING", "RUN_READER", "WORKER_ALERT")


def owner_config_problems() -> list[str]:
    """Why the OWNER_* settings are unsafe ([] = fine): an owner login may not be a role principal, a
    deterministic producer or an agent principal other than a chat principal (the owner's own chat)."""
    from alt_agi.config import settings  # noqa: PLC0415
    from alt_agi.config.roles import Role, role_registry  # noqa: PLC0415

    if not settings.OWNER_PERSON_ID:
        return []
    reg = role_registry()
    owner = settings.owner_principals
    bad = owner & reg.names(Role.DETERMINISTIC_PRODUCER)
    bad |= owner & (reg.names(Role.AGENT) - settings.agent_chat_principals)
    for role in _CONFINED:
        bad |= owner & reg.names(Role[role])
    problems = [f"OWNER_PRINCIPALS {sorted(bad)} are agent, role or deterministic principals"] if bad else []
    try:
        owner_from_settings()
    except ValueError as exc:
        problems.append(f"OWNER_* settings do not form a valid person: {exc}")
    return problems
