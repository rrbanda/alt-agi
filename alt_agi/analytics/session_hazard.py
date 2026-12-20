"""Build a session hazard from stored fills and facts already fetched.

No network call and no model call. A missing book is an empty book.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi.contracts.book import BookFill, EquityBook
from alt_agi.contracts.hazard import SessionHazard, SymbolHazard

_ET = ZoneInfo("America/New_York")


def build_session_hazard(
    *,
    session_date: date,
    book: EquityBook | None,
    loss_limit: Decimal | None,
    hard_stops: tuple[str, ...],
    facts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return the stored typed output. ``day_pnl`` is realized from that session's fills only."""
    held = book if book is not None else EquityBook(cash=Decimal(0))
    day_fills = [fill for fill in held.fills if fill.filled_at.astimezone(_ET).date() == session_date]
    pnl = _realized(day_fills)
    breached = _loss_breached(loss_limit, pnl)
    by_symbol = {str(fact["symbol"]): fact for fact in facts}
    names = _names(hard_stops, by_symbol, day_fills, held)
    rows = [_symbol_row(name, by_symbol.get(name, {}), hard_stops) for name in sorted(names)]
    stand_down = breached or _hard_hit(rows)
    hazard = SessionHazard(
        session_date=session_date,
        stand_down=stand_down,
        day_pnl=format(pnl, "f"),
        loss_limit=None if loss_limit is None else format(loss_limit, "f"),
        loss_limit_breached=breached,
        symbols=rows,
        clean=stand_down and not day_fills,
    )
    return hazard.model_dump(mode="json")


def _loss_breached(loss_limit: Decimal | None, pnl: Decimal) -> bool:
    return loss_limit is not None and pnl <= -loss_limit


def _names(
    hard_stops: tuple[str, ...], by_symbol: dict[str, Any], day_fills: list[BookFill], book: EquityBook
) -> set[str]:
    names = set(hard_stops) | set(by_symbol) | {fill.symbol for fill in day_fills}
    names |= {position.symbol for position in book.positions}
    return names


def _hard_hit(rows: list[SymbolHazard]) -> bool:
    return any(row.hard_stop and (row.halt or row.earnings_today or row.filing_since_prior_close) for row in rows)


def _symbol_row(symbol: str, fact: dict[str, Any], hard_stops: tuple[str, ...]) -> SymbolHazard:
    return SymbolHazard(
        symbol=symbol,
        halt=bool(fact.get("halt")),
        earnings_today=bool(fact.get("earnings_today")),
        filing_since_prior_close=bool(fact.get("filing_since_prior_close")),
        hard_stop=symbol in hard_stops,
    )


def _realized(fills: list[BookFill]) -> Decimal:
    grouped: dict[str, list[BookFill]] = defaultdict(list)
    for fill in fills:
        grouped[fill.symbol].append(fill)
    total = Decimal(0)
    for group in grouped.values():
        total += _pair(group, "buy", "sell", long=True)
        total += _pair(group, "sell_short", "buy_to_cover", long=False)
    return total


def _pair(fills: list[BookFill], entry: str, exit_side: str, *, long: bool) -> Decimal:
    lots: list[list[Decimal]] = []
    pnl = Decimal(0)
    for fill in sorted(fills, key=lambda item: item.filled_at):
        if fill.side == entry:
            lots.append([fill.quantity, fill.price])
        elif fill.side == exit_side:
            left = fill.quantity
            while left > 0 and lots:
                take = min(left, lots[0][0])
                cash = take * lots[0][1]
                out = take * fill.price
                pnl += (out - cash) if long else (cash - out)
                lots[0][0] -= take
                left -= take
                if lots[0][0] == 0:
                    lots.pop(0)
    return pnl
