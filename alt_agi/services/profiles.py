"""Read a persona profile and decide whether a strategy gets the opening-range gate.

Market-wide premarket records stay on their own clock. The per-snapshot catalyst and
ranking chain, the lever report, and the intelligence-gate check run only for the
seeded systematic day trader (``implementation_id=orb-v1``, ``decision_right=gate``).
This service never submits an order.
"""

from __future__ import annotations

from alt_agi.contracts.profile import BUILTIN_PROFILES, ORB_STRATEGY_ID, PersonaProfile
from alt_agi.storage.duckdb_database import DuckDatabase, get_duck
from alt_agi.storage.repos.profiles import ProfileRepo

ORB_GATE_ONLY = (
    "The opening-range gate and its levers belong to the systematic day trader "
    "(ALT-ORB-01). This strategy_id is not that profile, so no effect is computed."
)


# Builtin profiles are code: ALT-ORB-01 and the other builtins never depend on a database row
# (a missing / failed seed or a lookup error cannot stop the opening-range gate, its runs,
# or the lever and gate reports alt-backend reads). The table holds custom profiles.
_BUILTIN = {profile.strategy_id: profile for profile in BUILTIN_PROFILES}


async def get_profile(strategy_id: str) -> PersonaProfile | None:
    builtin = _BUILTIN.get(strategy_id)
    if builtin is not None:
        return builtin
    return await ProfileRepo(get_duck()).get(strategy_id)


async def list_profiles() -> list[PersonaProfile]:
    """Builtins from code, then custom profiles from the table."""
    custom = [p for p in await ProfileRepo(get_duck()).list_profiles() if p.strategy_id not in _BUILTIN]
    return [*BUILTIN_PROFILES, *custom]


class ProfileSkillRefused(ValueError):
    """The skill is not listed on the stored profile for this strategy_id."""


async def require_skill(strategy_id: str, skill: str) -> PersonaProfile:
    """The profile for ``strategy_id`` must list ``skill``. Missing profile refuses."""
    profile = await get_profile(strategy_id)  # builtins (ALT-ORB-01 included) come from code
    if profile is None:
        msg = f"no persona profile for strategy_id {strategy_id!r}"
        raise ProfileSkillRefused(msg)
    if skill not in profile.skill_ids:
        msg = f"{skill} is not a skill of the {strategy_id} profile"
        raise ProfileSkillRefused(msg)
    return profile


async def save_profile(profile: PersonaProfile) -> None:
    """Store a non-builtin profile. Builtin rows stay the ones seeded from code."""
    await ProfileRepo(get_duck()).insert_profile(profile)


async def is_orb_gate(db: DuckDatabase | None, strategy_id: str | None) -> bool:
    """True only for ALT-ORB-01 (a code constant: no database read). ``db`` is accepted for
    the callers' signature and not used."""
    del db
    return strategy_id == ORB_STRATEGY_ID
