"""Persona profiles: read, list, store; whether a strategy is the opening-range gate.

Builtin profiles (ALT-ORB-01) are code — a missing table, a failed read or a bad row can never
change ALT-ORB-01's identity, its agent runs or the lever and gate reports alt-backend reads.
Custom (advisory) profiles live in ``persona_profiles``. This service never submits an order.
"""

from __future__ import annotations

from alt_agi.contracts.errors import ValidationFailed
from alt_agi.contracts.profile import ADVISE_SKILLS, BUILTIN_PROFILES, ORB_STRATEGY_ID, TEMPLATES, PersonaProfile
from alt_agi.storage.duckdb_database import DuckDatabase, get_duck
from alt_agi.storage.repos.profiles import ProfileRepo

ORB_GATE_ONLY = (
    "The opening-range gate and its levers belong to the systematic day trader "
    "(ALT-ORB-01). This strategy_id is not that profile, so no effect is computed."
)

_BUILTIN = {profile.strategy_id: profile for profile in BUILTIN_PROFILES}


def _current_skills(profile: PersonaProfile) -> PersonaProfile:
    """An advisory profile's skills are code (ADVISE_SKILLS), like ORB's: a stored document keeps the
    list it was saved with, so a skill added later reaches existing pots too."""
    if profile.decision_right != "advise" or profile.skill_ids == ADVISE_SKILLS:
        return profile
    return profile.model_copy(update={"skill_ids": ADVISE_SKILLS})


async def get_profile(strategy_id: str) -> PersonaProfile | None:
    builtin = _BUILTIN.get(strategy_id)
    if builtin is not None:
        return builtin
    stored = await ProfileRepo(get_duck()).get(strategy_id)
    return _current_skills(stored) if stored is not None else None


async def list_profiles() -> list[PersonaProfile]:
    """Builtins from code, then the stored advisory profiles."""
    custom = [
        _current_skills(p) for p in await ProfileRepo(get_duck()).list_profiles() if p.strategy_id not in _BUILTIN
    ]
    return [*BUILTIN_PROFILES, *custom]


async def advisory_profiles() -> list[PersonaProfile]:
    return [p for p in await list_profiles() if p.decision_right == "advise"]


class ProfileSkillRefused(ValueError):
    """The skill is not listed on the profile for this strategy_id."""


async def require_skill(strategy_id: str, skill: str) -> PersonaProfile:
    """The profile for ``strategy_id`` must list ``skill``. A missing profile refuses."""
    profile = await get_profile(strategy_id)  # builtins (ALT-ORB-01 included) come from code
    if profile is None:
        msg = f"no persona profile for strategy_id {strategy_id!r}"
        raise ProfileSkillRefused(msg)
    if skill not in profile.skill_ids:
        msg = f"{skill} is not a skill of the {strategy_id} profile"
        raise ProfileSkillRefused(msg)
    return profile


async def save_profile(profile: PersonaProfile) -> bool:
    """Store an advisory profile (True = created). Builtins and gates are refused (422)."""
    if profile.strategy_id in _BUILTIN or profile.decision_right != "advise" or profile.builtin:
        raise ValidationFailed(detail=f"{profile.strategy_id!r} is a builtin / gate profile and is not stored")
    if profile.template not in TEMPLATES:
        raise ValidationFailed(detail=f"unknown template {profile.template!r}; known: {sorted(TEMPLATES)}")
    return await ProfileRepo(get_duck()).upsert(profile)


async def is_orb_gate(db: DuckDatabase | None, strategy_id: str | None) -> bool:
    """True only for ALT-ORB-01 (a code constant: no database read)."""
    del db
    return strategy_id == ORB_STRATEGY_ID
