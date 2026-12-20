"""Household membership: which investor profiles an advisor read may name."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from alt_agi.contracts.core import SourceType
from alt_agi.contracts.household import Household
from alt_agi.contracts.profile import ADV_STRATEGY_ID
from alt_agi.services.profiles import get_profile
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.snapshots import SnapshotRepo

_ACCOUNT = {SourceType.PAPER_ACTUAL.value, SourceType.LIVE_ACTUAL.value}


def household_errors(body: dict[str, Any]) -> list[str]:
    """Shape errors for the advisor's research snapshot. Empty for every other snapshot."""
    if not _is_household(body):
        return []
    raw_context = body.get("context")
    context = raw_context if isinstance(raw_context, dict) else {}
    if context.get("source_type") not in _ACCOUNT:
        return ["A household is paper or live account research."]
    payload = body.get("payload")
    if not isinstance(payload, dict):
        return ["A household needs a payload."]
    try:
        Household.model_validate(payload)
    except ValidationError as exc:
        return [_error(item) for item in exc.errors()]
    return []


async def household_link_errors(body: dict[str, Any]) -> list[str]:
    """Each account must be an existing investor profile other than the advisor."""
    household = _parsed(body)
    if household is None:
        return []
    errors: list[str] = []
    for account in household.accounts:
        profile = await get_profile(account.strategy_id)
        if profile is None or profile.category != "investor" or profile.strategy_id == ADV_STRATEGY_ID:
            errors.append(f"household: {account.strategy_id} is not an investor profile")
    return errors


async def linked_investor_ids(environment: str) -> set[str]:
    """Strategy ids on the newest stored household for each household id, in this environment."""
    rows = await SnapshotRepo(get_duck()).list(
        snapshot_type="RESEARCH",
        strategy_id=ADV_STRATEGY_ID,
        environment=environment,
        exclude_fixtures=True,
        limit=200,
    )
    return _latest_members(rows)


def _is_household(body: dict[str, Any]) -> bool:
    if body.get("snapshot_type") != "RESEARCH":
        return False
    raw_context = body.get("context")
    context = raw_context if isinstance(raw_context, dict) else {}
    return context.get("strategy_id") == ADV_STRATEGY_ID


def _parsed(body: dict[str, Any]) -> Household | None:
    if household_errors(body):
        return None
    if not _is_household(body):
        return None
    payload = body.get("payload")
    if not isinstance(payload, dict):
        return None
    try:
        return Household.model_validate(payload)
    except ValidationError:
        return None


def _error(item: Any) -> str:
    loc = item["loc"]
    field = loc[0] if loc else "payload"
    return f"household: {field}: {item['msg']}"


def _latest_members(rows: list[dict[str, Any]]) -> set[str]:
    seen: set[str] = set()
    members: set[str] = set()
    for row in rows:
        payload = row.get("payload")
        if not isinstance(payload, dict):
            continue
        try:
            household = Household.model_validate(payload)
        except ValidationError:
            continue
        if household.household_id in seen:
            continue
        seen.add(household.household_id)
        members.update(account.strategy_id for account in household.accounts)
    return members
