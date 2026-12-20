"""ProfileCheck: an advisory profile's rules evaluated against its book, ideas and public facts.

One typed output for every persona. Each rule (and each open idea) yields a result with a
status — ``ok``, ``attention`` (worth a look), ``breach`` (a rule is broken) or ``unknown`` (a
fact the rule needs could not be fetched; named in ``data_gaps``, never silently ok) — the
values it used and where they came from. ``clean`` means every result is ``ok``.

Produced only by the deterministic profile check (no LLM); never read by an execution system.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

RuleStatus = Literal["ok", "attention", "breach", "unknown"]


class RuleResult(BaseModel):
    """One rule (or one idea check) evaluated."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule: str = Field(min_length=1, max_length=80, description="rule kind, or idea:<symbol>:<check>")
    status: RuleStatus
    summary: str = Field(min_length=1, max_length=500)
    symbols: list[str] = Field(default_factory=list, max_length=60)
    # Numbers as decimal strings (exact, citable); None when not computed.
    values: dict[str, str | None] = Field(default_factory=dict)
    sources: list[str] = Field(default_factory=list, max_length=10)


class ProfileCheck(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy_id: str
    template: str
    session_date: date
    results: list[RuleResult]
    counts: dict[str, int]
    data_gaps: list[str] = Field(default_factory=list, max_length=100)
    clean: bool

    @model_validator(mode="after")
    def _consistent(self) -> ProfileCheck:
        statuses = [r.status for r in self.results]
        if self.clean != all(s == "ok" for s in statuses):
            msg = "clean must be true exactly when every result is ok"
            raise ValueError(msg)
        return self
