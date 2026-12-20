"""Read a persona profile and decide whether a strategy gets the opening-range gate.

Market-wide premarket records stay on their own clock. The per-snapshot catalyst and
ranking chain, the lever report, and the intelligence-gate check run only for the
seeded systematic day trader (``implementation_id=orb-v1``, ``decision_right=gate``).
This service never submits an order.
"""

from __future__ import annotations

from alt_agi.contracts.profile import ORB_IMPLEMENTATION_ID, ORB_STRATEGY_ID, PersonaProfile
from alt_agi.storage.duckdb_database import DuckDatabase, get_duck
from alt_agi.storage.repos.profiles import ProfileRepo

ORB_GATE_ONLY = (
    "The opening-range gate and its levers belong to the systematic day trader "
    "(ALT-ORB-01). This strategy_id is not that profile, so no effect is computed."
)


def _is_orb_gate(profile: PersonaProfile | None) -> bool:
    return (
        profile is not None
        and profile.strategy_id == ORB_STRATEGY_ID
        and profile.implementation_id == ORB_IMPLEMENTATION_ID
        and profile.decision_right == "gate"
        and profile.builtin
    )


async def get_profile(strategy_id: str) -> PersonaProfile | None:
    return await ProfileRepo(get_duck()).get(strategy_id)


async def list_profiles() -> list[PersonaProfile]:
    return await ProfileRepo(get_duck()).list_profiles()


class ProfileSkillRefused(ValueError):
    """The skill is not listed on the stored profile for this strategy_id."""


async def require_skill(strategy_id: str, skill: str) -> PersonaProfile:
    """The profile for ``strategy_id`` must list ``skill``. Missing profile refuses."""
    profile = await get_profile(strategy_id)
    if profile is None:
        raise ProfileSkillRefused(f"no persona profile for strategy_id {strategy_id!r}")
    if skill not in profile.skill_ids:
        raise ProfileSkillRefused(f"{skill} is not a skill of the {strategy_id} profile")
    return profile


async def save_profile(profile: PersonaProfile) -> None:
    """Store a non-builtin profile. Builtin rows stay the ones seeded from code."""
    await ProfileRepo(get_duck()).insert_profile(profile)


async def is_orb_gate(db: DuckDatabase, strategy_id: str | None) -> bool:
    """True only for the seeded ALT-ORB-01 profile. Any other id is not the gate."""
    if not strategy_id:
        return False
    return _is_orb_gate(await ProfileRepo(db).get(strategy_id))
