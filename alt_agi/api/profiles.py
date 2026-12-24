"""Persona profiles: list, read (with that day's check), create / update, run the check.

A profile says who a strategy_id is and the rules they follow; it never accepts an order.
ALT-ORB-01 is the builtin gate (code, read-only here). Advisory profiles are created and
updated by a UI or an admin, never by an agent; their check runs daily at 16:05 ET (or now,
admin: ``POST /v1/profiles/{strategy_id}/check``).
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from alt_agi.api.auth import require_token
from alt_agi.config import settings
from alt_agi.contracts.errors import Forbidden, NotFound, ValidationFailed
from alt_agi.contracts.profile import (
    CHANNEL_PATTERN,
    STRATEGY_PATTERN,
    TEMPLATES,
    ProfileUniverse,
    Rule,
    profile_from_template,
)
from alt_agi.market_calendar import session_date_et
from alt_agi.services.pot_reviews import pot_reviews, record_channel
from alt_agi.services.principals import Principal
from alt_agi.services.profile_checks import check_profile, latest_check
from alt_agi.services.profiles import get_profile, list_profiles, save_profile
from alt_agi.services.provenance import is_agent_principal

router = APIRouter(prefix="/v1/profiles", tags=["profiles"])

StrategyPath = Annotated[str, Field(pattern=STRATEGY_PATTERN)]


class ProfileInput(BaseModel):
    """An advisory profile: a template, its rules and (optionally) a display name / universe."""

    model_config = ConfigDict(extra="forbid")

    template: str = Field(description=f"one of {sorted(TEMPLATES)}")
    rules: list[Rule] = Field(default_factory=list, max_length=20)
    environment: Literal["paper", "live"] = "paper"
    persona: str | None = Field(default=None, min_length=1, max_length=80)
    universe: ProfileUniverse | None = None
    owner: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._:-]{1,64}$", description="person_id of the owner")
    label: str | None = Field(
        default=None, min_length=1, max_length=80, description="how the pot is shown, e.g. Retirement (IRA)"
    )


def require_person_writer(principal: Principal | None) -> None:
    """A UI identity (COPILOT_PRINCIPALS) or an admin; never an agent (it would rewrite its own rules)."""
    name = getattr(principal, "name", None)
    if principal is None or is_agent_principal(name):
        raise Forbidden(detail={"error": "PROFILE_WRITE_FORBIDDEN", "message": "agents may not write profiles"})
    if not (principal.has("admin") or name in settings.copilot_principals):
        raise Forbidden(
            detail={
                "error": "PROFILE_WRITE_FORBIDDEN",
                "message": "profiles are written by a UI principal (ALT_AGI_COPILOT_PRINCIPALS) or an admin",
            }
        )


@router.get("")
async def list_persona_profiles(_principal: Principal = Depends(require_token)) -> dict:
    """ALT-ORB-01 (builtin gate) and the stored advisory profiles."""
    profiles = await list_profiles()
    return {"profiles": [p.model_dump(mode="json") for p in profiles], "count": len(profiles)}


@router.get("/reviews")
async def get_pot_reviews(
    session_date: date | None = Query(None, description="Default: today's (or the last) NYSE session"),
    window_days: int = Query(1, ge=1, le=31, description="Trading days ending on session_date"),
    _principal: Principal = Depends(require_token),
) -> dict:
    """Every advisory pot's stored checks over the window and whether its review ran — ``due`` lists the
    pots whose latest check is not clean and not yet reviewed (the quiet daily review's data gate)."""
    return await pot_reviews(_principal, session_date or date.fromisoformat(session_date_et()), window_days)


@router.get("/templates")
async def list_profile_templates(_principal: Principal = Depends(require_token)) -> dict:
    """The persona templates a profile starts from, with example rules."""
    return {"templates": [t.model_dump(mode="json") for t in TEMPLATES.values()]}


@router.get("/{strategy_id}")
async def get_persona_profile(
    strategy_id: StrategyPath,
    session_date: date | None = Query(None, description="the check of this session (default: today ET)"),
    _principal: Principal = Depends(require_token),
) -> dict:
    """The profile and, for an advisory profile, that session's ProfileCheck (when the caller may read it)."""
    profile = await get_profile(strategy_id)
    if profile is None:
        raise NotFound(detail=f"No persona profile for strategy_id {strategy_id!r}")
    out: dict = {"profile": profile.model_dump(mode="json"), "check": None}
    if profile.decision_right != "advise":
        return out
    day = session_date or date.fromisoformat(session_date_et())
    if isinstance(_principal, Principal) and not _principal.can_access_record(None, profile.environment):
        return out
    row = await latest_check(strategy_id, profile.environment, day)
    if row is not None:
        out["check"] = {
            k: row.get(k)
            for k in ("intelligence_id", "model_id", "skill_name", "recorded_at", "session_date", "typed_output")
        }
        # the record keeps its session date in its context (#184: was always null here)
        out["check"]["session_date"] = row.get("session_date") or (row.get("context") or {}).get("session_date")
    return out


@router.put("/{strategy_id}")
async def put_persona_profile(
    strategy_id: StrategyPath, body: ProfileInput, _principal: Principal = Depends(require_token)
) -> dict:
    """Create or replace an advisory profile from a template and its rules (201-like ``created``)."""
    require_person_writer(_principal)
    if body.template not in TEMPLATES:
        raise NotFound(detail=f"unknown template {body.template!r}; known: {sorted(TEMPLATES)}")
    if body.owner is not None:
        from alt_agi.services.persons import get_person  # noqa: PLC0415

        if await get_person(body.owner) is None:
            raise ValidationFailed(detail=f"owner {body.owner!r} is not a known person")
    profile = profile_from_template(strategy_id, body.template, tuple(body.rules), body.environment)
    stored = await get_profile(strategy_id)
    channel = stored.channel_id if stored is not None else None  # the bridge's, not the UI's, to change
    fields = (("persona", body.persona), ("universe", body.universe), ("owner", body.owner), ("label", body.label),
              ("channel_id", channel))  # fmt: skip
    updates = {k: v for k, v in fields if v is not None}
    if updates:
        profile = profile.model_validate({**profile.model_dump(), **updates})
    created = await save_profile(profile)
    return {"created": created, "profile": profile.model_dump(mode="json")}


class ChannelInput(BaseModel):
    """The chat channel the alt-infra bridge created for this pot (``null`` clears it)."""

    model_config = ConfigDict(extra="forbid")

    channel_id: str | None = Field(pattern=CHANNEL_PATTERN, description="e.g. a Mattermost channel id")


@router.put("/{strategy_id}/channel")
async def put_pot_channel(
    strategy_id: StrategyPath, body: ChannelInput, _principal: Principal = Depends(require_token)
) -> dict:
    """Record an advisory pot's chat channel (the alt-infra bridge only: RUN_READER_PRINCIPALS; anyone
    else, admins included, 403). ``GET /v1/profiles/reviews`` returns it per pot."""
    return await record_channel(_principal, strategy_id, body.channel_id)


@router.post("/{strategy_id}/check")
async def run_profile_check(
    strategy_id: StrategyPath,
    session_date: date | None = Query(None),
    dry_run: bool = Query(False, description="evaluate and return the check without storing it"),
    _principal: Principal = Depends(require_token),
) -> dict:
    """Run this advisory profile's check now (admin)."""
    profile = await get_profile(strategy_id)
    if profile is None:
        raise NotFound(detail=f"No persona profile for strategy_id {strategy_id!r}")
    day = session_date or date.fromisoformat(session_date_et())
    return await check_profile(profile, day, publish=not dry_run)
