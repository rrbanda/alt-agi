"""Shared pieces of the profile rule evaluators: the check inputs and the result builder."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from alt_agi.analytics.profile_facts import Facts
from alt_agi.contracts import profile as p
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.journal import ProfileIdea
from alt_agi.contracts.profile_check import RuleResult

WARN = Decimal("0.8")  # share of a budget / limit at which a result needs attention


@dataclass
class CheckInputs:
    profile: p.PersonaProfile
    on: date
    book: EquityBook | None
    ideas: list[ProfileIdea]
    facts: Facts
    member_checks: dict[str, dict[str, Any] | None] = field(default_factory=dict)  # household members


def result(rule: str, status: str, summary: str, **kw: Any) -> RuleResult:
    return RuleResult(rule=rule, status=status, summary=summary, **kw)  # type: ignore[arg-type]


def no_book(kind: str) -> RuleResult:
    return result(kind, "unknown", "No equity book is stored for this profile, so this rule cannot be checked.")


def held_symbols(book: EquityBook) -> list[str]:
    return sorted({pos.symbol for pos in book.positions})
