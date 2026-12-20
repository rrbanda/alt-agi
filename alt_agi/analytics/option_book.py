"""Long-option exposure and the short-premium cycle, from the stored book.

No network call, no option chain, no greeks, and no IV. Premium is the cash
already paid or received on the fills. A missing opening fill leaves premium unset.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from alt_agi.contracts.book import BookFill, BookPosition, EquityBook
from alt_agi.contracts.option_book import DatedEvent, OptionExposure, OptionLine, PremiumCycle, ShortOptionLine


def _premium_total(lines: list[OptionLine]) -> Decimal | None:
    known = [line.premium for line in lines if line.premium is not None]
    if len(known) != len(lines):
        return None
    return sum((Decimal(item) for item in known), Decimal(0))


def _over_limit(limit: Decimal | None, total: Decimal | None) -> bool:
    if limit is None or total is None:
        return False
    return total > limit


def _money(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def build_option_exposure(
    *,
    book: EquityBook | None,
    as_of: date,
    premium_limit: Decimal | None,
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    """Long option lines only. Events after expiry are dropped."""
    held = [row for row in (book.positions if book else []) if row.side == "long" and row.contract is not None]
    lines = [_long_line(row, book.fills if book else []) for row in held]
    inside = _events_for(events, as_of, [line.expiry for line in lines])
    total = _premium_total(lines)
    breached = _over_limit(premium_limit, total)
    exposure = OptionExposure(
        lines=lines,
        events_inside_expiration=inside,
        premium_at_risk=None if total is None else _money(total),
        premium_limit=None if premium_limit is None else _money(premium_limit),
        breached=breached,
        clean=not lines,
    )
    return exposure.model_dump(mode="json")


def build_premium_cycle(
    *,
    book: EquityBook | None,
    as_of: date,
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    """Short option lines. A short call is uncovered when shares held are below assignment."""
    held = book.positions if book else []
    shorts = [row for row in held if row.side == "short" and row.contract is not None]
    lines = [_short_line(row, held, events, as_of) for row in shorts]
    blocked = any(line.events_inside_cycle for line in lines)
    cycle = PremiumCycle(
        lines=lines,
        blocked=blocked,
        clean=not blocked and not any(line.uncovered_call for line in lines),
    )
    return cycle.model_dump(mode="json")


def _long_line(row: BookPosition, fills: list[BookFill]) -> OptionLine:
    contract = row.contract
    assert contract is not None
    premium = _premium(fills, contract.occ_symbol, contract.multiplier)
    return OptionLine(
        occ_symbol=contract.occ_symbol,
        underlying=contract.underlying,
        expiry=contract.expiry,
        right=contract.right,
        strike=_money(contract.strike),
        quantity=_money(row.quantity),
        premium=None if premium is None else _money(premium),
    )


def _short_line(
    row: BookPosition,
    positions: list[BookPosition],
    events: list[dict[str, Any]],
    as_of: date,
) -> ShortOptionLine:
    contract = row.contract
    assert contract is not None
    shares = _shares_held(positions, contract.underlying)
    assignment = row.quantity * Decimal(contract.multiplier)
    inside = _events_for(events, as_of, [contract.expiry])
    return ShortOptionLine(
        occ_symbol=contract.occ_symbol,
        underlying=contract.underlying,
        expiry=contract.expiry,
        right=contract.right,
        assignment_shares=_money(assignment),
        shares_held=_money(shares),
        uncovered_call=contract.right == "call" and shares < assignment,
        events_inside_cycle=inside,
    )


def _shares_held(positions: list[BookPosition], underlying: str) -> Decimal:
    return sum(
        (row.quantity for row in positions if row.contract is None and row.side == "long" and row.symbol == underlying),
        Decimal(0),
    )


def _premium(fills: list[BookFill], occ: str, multiplier: int) -> Decimal | None:
    paid = Decimal(0)
    seen = False
    for fill in fills:
        if fill.contract is None or fill.contract.occ_symbol != occ:
            continue
        cash = fill.price * fill.quantity * Decimal(multiplier)
        if fill.side == "buy_to_open":
            paid += cash
            seen = True
        elif fill.side == "sell_to_close":
            paid -= cash
            seen = True
    return paid if seen else None


def _events_for(events: list[dict[str, Any]], as_of: date, expiries: list[date]) -> list[DatedEvent]:
    found: list[DatedEvent] = []
    for item in events:
        day = date.fromisoformat(str(item["date"]))
        if any(as_of <= day <= expiry for expiry in expiries):
            found.append(DatedEvent(label=str(item["label"]), event_date=day))
    return found
