"""Checks every open idea carries by itself (pure; no I/O).

For each open ``ProfileIdea``: has the close crossed the invalidation level, does an earnings
report fall inside the planned hold, has a new SEC filing arrived since the idea was written,
and has the planned hold run out while the name is still held.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from alt_agi.analytics.profile_facts import Facts, money
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.journal import ProfileIdea
from alt_agi.contracts.profile_check import RuleResult, RuleStatus


def _r(idea: ProfileIdea, check: str, status: RuleStatus, summary: str, **kw: Any) -> RuleResult:
    return RuleResult(rule=f"idea:{idea.symbol}:{check}", status=status, summary=summary, symbols=[idea.symbol], **kw)


def _invalidation(idea: ProfileIdea, facts: Facts, on: date) -> list[RuleResult]:
    if idea.invalidation_price is None:
        return []
    close = facts.close(idea.symbol, on)
    level = idea.invalidation_price
    if close is None:
        return [_r(idea, "invalidation", "unknown", f"No close for {idea.symbol} to compare with the level.")]
    broken = close < level if idea.side == "long" else close > level
    values = {"close": money(close), "invalidation": money(level)}
    if broken:
        word = "below" if idea.side == "long" else "above"
        return [
            _r(
                idea,
                "invalidation",
                "breach",
                f"{idea.symbol} closed {money(close)}, {word} the "
                f"{money(level)} invalidation level of this {idea.side} idea.",
                values=values,
                sources=["yfinance close"],
            )
        ]
    return [
        _r(
            idea,
            "invalidation",
            "ok",
            f"{idea.symbol} {money(close)} has not crossed {money(level)}.",
            values=values,
            sources=["yfinance close"],
        )
    ]


def _earnings_in_hold(idea: ProfileIdea, facts: Facts, on: date) -> list[RuleResult]:
    if idea.hold_until is None or idea.hold_until < on:
        return []
    nxt = facts.next_earnings(idea.symbol, on)
    if not facts.earnings_known(idea.symbol):
        return [_r(idea, "earnings_in_hold", "unknown", f"Earnings dates for {idea.symbol} could not be fetched.")]
    if nxt is not None and nxt <= idea.hold_until:
        return [
            _r(
                idea,
                "earnings_in_hold",
                "attention",
                f"{idea.symbol} reports {nxt.isoformat()}, inside the planned hold to {idea.hold_until.isoformat()}.",
                sources=["yfinance earnings"],
            )
        ]
    return [_r(idea, "earnings_in_hold", "ok", "No earnings report inside the planned hold.")]


def _new_filings(idea: ProfileIdea, facts: Facts) -> list[RuleResult]:
    if idea.symbol not in facts.filings:
        return [_r(idea, "new_filing", "unknown", f"SEC filings for {idea.symbol} could not be fetched.")]
    newer = [(d, form) for d, form in facts.filings[idea.symbol] if d > idea.opened_on]
    if newer:
        listed = ", ".join(f"{form} {d.isoformat()}" for d, form in newer[:5])
        return [
            _r(idea, "new_filing", "attention", f"Filed since the idea was written: {listed}.", sources=["SEC EDGAR"])
        ]
    return [_r(idea, "new_filing", "ok", "No SEC filing since the idea was written.")]


def _hold_expired(idea: ProfileIdea, book: EquityBook | None, on: date) -> list[RuleResult]:
    if idea.hold_until is None or idea.hold_until >= on or book is None:
        return []
    held = any(p.symbol == idea.symbol for p in book.positions)
    if held:
        return [
            _r(
                idea,
                "hold_expired",
                "attention",
                f"The planned hold ended {idea.hold_until.isoformat()} and {idea.symbol} is still held.",
            )
        ]
    return []


def idea_results(ideas: list[ProfileIdea], book: EquityBook | None, facts: Facts, on: date) -> list[RuleResult]:
    out: list[RuleResult] = []
    for idea in ideas:
        if idea.status != "open":
            continue
        out += _invalidation(idea, facts, on)
        out += _earnings_in_hold(idea, facts, on)
        out += _new_filings(idea, facts)
        out += _hold_expired(idea, book, on)
    return out
