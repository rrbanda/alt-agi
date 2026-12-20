"""Public facts and book arithmetic the profile check reads (pure; no I/O).

``Facts`` is filled by ``services.profile_facts`` from alt-agi's providers. A fact that could
not be fetched is absent and named in ``gaps``; a rule that needs it reports ``unknown``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from alt_agi.contracts.book import BookFill, BookPosition, EquityBook


@dataclass
class MacroEvent:
    day: date
    time_et: str | None
    title: str


@dataclass
class Facts:
    """Facts for one check: per-symbol series and events, the macro calendar, and the gaps."""

    closes: dict[str, list[tuple[date, Decimal]]] = field(default_factory=dict)  # ascending by day
    earnings: dict[str, list[date]] = field(default_factory=dict)
    dividends: dict[str, list[tuple[date, Decimal]]] = field(default_factory=dict)
    filings: dict[str, list[tuple[date, str]]] = field(default_factory=dict)
    halted: dict[str, bool] = field(default_factory=dict)
    macro: list[MacroEvent] | None = None
    gaps: list[str] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)  # fact family -> provider

    def close(self, symbol: str, on: date) -> Decimal | None:
        series = [c for d, c in self.closes.get(symbol, []) if d <= on]
        return series[-1] if series else None

    def earnings_known(self, symbol: str) -> bool:
        """True when the earnings dates of ``symbol`` were fetched (an empty list is a known "none")."""
        return symbol in self.earnings

    def next_earnings(self, symbol: str, on: date) -> date | None:
        """The next report on/after ``on`` (None: none scheduled, or not fetched — see ``earnings_known``)."""
        upcoming = [d for d in self.earnings.get(symbol, []) if d >= on]
        return upcoming[0] if upcoming else None


def money(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), "f")


def pct(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), "f")


def equity_longs(book: EquityBook) -> list[BookPosition]:
    return [p for p in book.positions if p.contract is None and p.side == "long"]


def mark(position: BookPosition, facts: Facts, on: date) -> Decimal | None:
    """The position's own mark, else the latest close on/before ``on``."""
    return position.mark if position.mark is not None else facts.close(position.symbol, on)


def long_weights(book: EquityBook, facts: Facts, on: date) -> tuple[dict[str, Decimal], list[str]]:
    """Percent of book value per long equity holding (cash + marked longs) and the unmarked names."""
    values: dict[str, Decimal] = {}
    missing: list[str] = []
    for position in equity_longs(book):
        price = mark(position, facts, on)
        if price is None:
            missing.append(position.symbol)
            continue
        values[position.symbol] = values.get(position.symbol, Decimal(0)) + position.quantity * price
    total = book.cash + sum(values.values(), Decimal(0))
    if total <= 0:
        return {}, missing
    return {sym: v * 100 / total for sym, v in values.items()}, missing


_PAIRS = {
    "buy": ("buy", "sell"),
    "sell_short": ("sell_short", "buy_to_cover"),
    "buy_to_open": ("buy_to_open", "sell_to_close"),
    "sell_to_open": ("sell_to_open", "buy_to_close"),
}
_SHORT_ENTRIES = frozenset({"sell_short", "sell_to_open"})


def _multiplier(fill: BookFill) -> Decimal:
    return Decimal(fill.contract.multiplier) if fill.contract is not None else Decimal(1)


def _key(fill: BookFill) -> str:
    return fill.contract.occ_symbol if fill.contract is not None else fill.symbol


def day_realized_pnl(fills: list[BookFill]) -> tuple[Decimal, list[str]]:
    """Realized P&L of round trips opened and closed within ``fills`` (FIFO per instrument and side).
    Returns the P&L and the instruments with an exit that has no entry in ``fills`` (not computable)."""
    pnl = Decimal(0)
    unmatched: list[str] = []
    for entry_side, exit_side in _PAIRS.values():
        by_key: dict[str, tuple[list[BookFill], list[BookFill]]] = {}
        for fill in sorted(fills, key=lambda f: f.filled_at):
            if fill.side in (entry_side, exit_side):
                entries, exits = by_key.setdefault(_key(fill), ([], []))
                (entries if fill.side == entry_side else exits).append(fill)
        for key, (entries, exits) in by_key.items():
            got, left = _match(entries, exits, entry_side in _SHORT_ENTRIES)
            pnl += got
            if left > 0:
                unmatched.append(key)
    return pnl, unmatched


def _match(entries: list[BookFill], exits: list[BookFill], short: bool) -> tuple[Decimal, Decimal]:
    pool = [[f.quantity, f.price, _multiplier(f)] for f in entries]
    pnl = Decimal(0)
    unmatched = Decimal(0)
    for fill in exits:
        need = fill.quantity
        while need > 0 and pool:
            take = min(need, pool[0][0])
            diff = (pool[0][1] - fill.price) if short else (fill.price - pool[0][1])
            pnl += take * diff * pool[0][2]
            pool[0][0] -= take
            need -= take
            if pool[0][0] == 0:
                pool.pop(0)
        unmatched += need
    return pnl, unmatched
