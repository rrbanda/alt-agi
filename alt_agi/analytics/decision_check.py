"""The book and idea as they would be after a considered trade, and what that changes (pure; no I/O)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from alt_agi.contracts.book import BookPosition, EquityBook
from alt_agi.contracts.decision_check import ConsideredAction, RuleChange
from alt_agi.contracts.journal import ProfileIdea

_OPENS: dict[str, Literal["long", "short"]] = {"buy": "long", "sell_short": "short"}
_CLOSES: dict[str, Literal["long", "short"]] = {"sell": "long", "buy_to_cover": "short"}
_RANK = {"ok": 0, "unknown": 1, "attention": 2, "breach": 3}


def _resize(positions: list[BookPosition], symbol: str, side: str, delta: Decimal) -> None:
    i = next((n for n, p in enumerate(positions) if p.symbol == symbol and p.side == side and p.contract is None), None)
    current = positions[i].quantity if i is not None else Decimal(0)
    quantity = current + delta
    if i is not None:
        positions.pop(i)
    if quantity > 0:
        positions.append(BookPosition(symbol=symbol, quantity=quantity, side=side))  # type: ignore[arg-type]


def book_after(book: EquityBook | None, action: ConsideredAction, price: Decimal | None) -> EquityBook | None:
    """The book with the considered trade applied (cash moves only when a price is known); unchanged
    without a quantity."""
    if action.quantity is None:
        return book
    base = book or EquityBook(cash=Decimal(0))
    positions = list(base.positions)
    side = _OPENS.get(action.side) or _CLOSES[action.side]
    sign = Decimal(1) if action.side in _OPENS else Decimal(-1)
    _resize(positions, action.symbol, side, sign * action.quantity)
    cash = base.cash
    if price is not None:
        flow = action.quantity * price
        cash += -flow if action.side in ("buy", "buy_to_cover") else flow
    return base.model_copy(update={"positions": positions, "cash": cash})


def idea_after(ideas: list[ProfileIdea], action: ConsideredAction, on: date) -> list[ProfileIdea]:
    """An opening trade carries an idea (side, planned hold, the written reason) for the idea checks."""
    side = _OPENS.get(action.side)
    if side is None:
        return ideas
    thesis = action.reason or "(no written reason yet)"
    idea = ProfileIdea(
        symbol=action.symbol,
        side=side,
        thesis=thesis,
        opened_on=on,
        hold_until=action.hold_until,
    )
    return [i for i in ideas if i.symbol != action.symbol] + [idea]


def changes(before: dict[str, Any], after: dict[str, Any], symbol: str) -> list[RuleChange]:
    """Results the trade makes worse or creates, worst first; results it improves are listed too."""
    prior = {r["rule"]: r["status"] for r in before["results"]}
    out = []
    for r in after["results"]:
        was = prior.get(r["rule"])
        touches = symbol in r.get("symbols", []) or r["rule"].startswith(f"idea:{symbol}:")
        if was != r["status"] or (was is None and touches):
            out.append(RuleChange(rule=r["rule"], before=was, after=r["status"], summary=r["summary"]))
    return sorted(out, key=lambda c: -_RANK[c.after])
