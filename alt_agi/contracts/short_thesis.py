"""A short thesis the person already wrote, and the cover note read from the book.

No locate, no borrow fee, and no opening-range catalyst veto. The thesis text is
stored as given.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ShortThesis(BaseModel):
    """Human-written short thesis stored on a RESEARCH snapshot for the short profile."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.-]{0,9}$")
    thesis: str = Field(min_length=1, max_length=400)
    cover_trigger: str = Field(min_length=1, max_length=200)


class CoverNote(BaseModel):
    """Whether the short is still open. ``clean`` means the book shows no short."""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    position_open: bool
    clean: bool
