"""A person and their pots: who owns which profiles (advisory pots) and strategies (autonomous pots).

People split money by purpose — a long-term core, an active satellite, an income pot — each its
own profile or strategy with its own rules. A ``Person`` names those pots and the alt-agi principals
that act for the person (in chat: the chat principal). Who is speaking is resolved from the
authenticated caller's principal, never from agent-supplied text.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from alt_agi.contracts.profile import STRATEGY_PATTERN

_ID = r"^[A-Za-z0-9._:-]{1,64}$"


class Person(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    person_id: str = Field(pattern=_ID)
    display_name: str = Field(min_length=1, max_length=80)
    # alt-agi principals that act for this person (e.g. the chat principal). One principal → one person.
    principals: tuple[str, ...] = Field(default=(), max_length=10)
    # Where the person is reached (delivery of reviews); never used to authorise.
    mattermost_user_ids: tuple[str, ...] = Field(default=(), max_length=5)
    # Autonomous pots: strategies alt-backend runs for this person (ids from the strategy shelf).
    strategies: tuple[str, ...] = Field(default=(), max_length=20)
    recorded_at: datetime | None = None


class PotLabel(BaseModel):
    """How a pot is shown to its owner, e.g. "Retirement (IRA)" or "Trading — learning account"."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy_id: str = Field(pattern=STRATEGY_PATTERN)
    label: str = Field(min_length=1, max_length=80)
