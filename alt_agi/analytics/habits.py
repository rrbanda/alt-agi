"""Targeted feedback from a pot's own records (pure; no I/O, no LLM).

Round trips from the book's fills (FIFO per instrument and side), then: how long winners were held
versus losers (the disposition effect: selling winners early, holding losers), turnover, and — per
rule — the results of trips held while that rule showed a breach versus trips without one (what
breaking it cost). What cannot be measured from stored data is named, never estimated.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from alt_agi.contracts.book import BookFill

_PAIRS = (("buy", "sell", "long"), ("sell_short", "buy_to_cover", "short"))
_Q = Decimal("0.01")


@dataclass(frozen=True)
class Trip:
    symbol: str
    side: str
    quantity: Decimal
    opened: date
    closed: date
    pnl: Decimal

    @property
    def days(self) -> int:
        return (self.closed - self.opened).days


def _trips_for(entries: list[BookFill], exits: list[BookFill], side: str) -> list[Trip]:
    pool: list[tuple[Decimal, BookFill]] = [(f.quantity, f) for f in entries]
    out: list[Trip] = []
    for fill in exits:
        need = fill.quantity
        while need > 0 and pool:
            left, entry = pool[0]
            take = min(need, left)
            diff = fill.price - entry.price if side == "long" else entry.price - fill.price
            out.append(Trip(fill.symbol, side, take, entry.filled_at.date(), fill.filled_at.date(), take * diff))
            need -= take
            pool[0] = (left - take, entry)
            if pool[0][0] == 0:
                pool.pop(0)
    return out


def round_trips(fills: list[BookFill]) -> list[Trip]:
    """Closed equity round trips (option fills are left out), oldest exit first."""
    trips: list[Trip] = []
    equity = sorted((f for f in fills if f.contract is None), key=lambda f: f.filled_at)
    for entry_side, exit_side, side in _PAIRS:
        for symbol in sorted({f.symbol for f in equity}):
            entries = [f for f in equity if f.symbol == symbol and f.side == entry_side]
            exits = [f for f in equity if f.symbol == symbol and f.side == exit_side]
            trips += _trips_for(entries, exits, side)
    return sorted(trips, key=lambda t: (t.closed, t.symbol))


def _money(value: Decimal) -> str:
    return format(value.quantize(_Q), "f")


def _avg_days(trips: list[Trip]) -> str | None:
    if not trips:
        return None
    return format((Decimal(sum(t.days for t in trips)) / len(trips)).quantize(Decimal("0.1")), "f")


def holding(trips: list[Trip]) -> dict[str, Any]:
    wins, losses = [t for t in trips if t.pnl > 0], [t for t in trips if t.pnl < 0]
    win_days, loss_days = _avg_days(wins), _avg_days(losses)
    ratio = None
    if win_days and loss_days and Decimal(win_days) > 0:
        ratio = format((Decimal(loss_days) / Decimal(win_days)).quantize(Decimal("0.01")), "f")
    return {
        "trips": len(trips),
        "wins": len(wins),
        "losses": len(losses),
        "realized_pnl": _money(sum((t.pnl for t in trips), Decimal(0))),
        "avg_days_held_wins": win_days,
        "avg_days_held_losses": loss_days,
        # > 1: losers were held longer than winners (the disposition effect); a number, not a verdict
        "loss_to_win_holding_ratio": ratio,
    }


def turnover(fills: list[BookFill]) -> dict[str, Any]:
    traded = sum((f.quantity * f.price for f in fills if f.contract is None), Decimal(0))
    return {"fills": len(fills), "traded_value": _money(traded)}


def _breached(checks: dict[date, dict[str, Any]], trip: Trip) -> set[str]:
    """Rule kinds with a breach naming the trip's symbol on a check while it was held."""
    kinds: set[str] = set()
    for day, check in checks.items():
        if trip.opened <= day <= trip.closed:
            for r in check.get("results") or []:
                rule = str(r.get("rule", ""))
                if r.get("status") == "breach" and trip.symbol in (r.get("symbols") or []):
                    kinds.add("idea" if rule.startswith("idea:") else rule)
    return kinds


def adherence(trips: list[Trip], checks: dict[date, dict[str, Any]], rules: list[str]) -> list[dict[str, Any]]:
    """Per rule: trips held while it was breached vs trips without a breach of it (count and P&L)."""
    breaches = [(_breached(checks, t), t) for t in trips]
    out = []
    for rule in [*rules, "idea"]:
        broken = [t for kinds, t in breaches if rule in kinds]
        kept = [t for kinds, t in breaches if rule not in kinds]
        if rule == "idea" and not broken:
            continue
        out.append(
            {
                "rule": rule,
                "trips_while_breached": len(broken),
                "pnl_while_breached": _money(sum((t.pnl for t in broken), Decimal(0))),
                "trips_without_breach": len(kept),
                "pnl_without_breach": _money(sum((t.pnl for t in kept), Decimal(0))),
            }
        )
    return out


def _cost(lots: list[list[Decimal]]) -> Decimal | None:
    qty = sum((q for q, _ in lots), Decimal(0))
    return sum((q * p for q, p in lots), Decimal(0)) / qty if qty > 0 else None


def _consume(lots: list[list[Decimal]], qty: Decimal) -> None:
    while qty > 0 and lots:
        take = min(qty, lots[0][0])
        lots[0][0] -= take
        qty -= take
        if lots[0][0] == 0:
            lots.pop(0)


def _close_on(closes: dict[str, list[tuple[date, Decimal]]], symbol: str, day: date) -> Decimal | None:
    series = [c for d, c in closes.get(symbol, []) if d <= day]
    return series[-1] if series else None


def _tally(counts: dict[str, int], kind: str, price: Decimal, cost: Decimal) -> None:
    if price > cost:
        counts[f"{kind}_gains"] += 1
    elif price < cost:
        counts[f"{kind}_losses"] += 1


def _sale_day(
    day: date, sells: dict[str, list[BookFill]], lots: dict[str, list[list[Decimal]]], closes: Any, counts: dict
) -> None:
    """Odean (1998): on a day with sales, each sold stock is a realized gain/loss (sale price vs average
    cost) and each other stock held is a paper gain/loss (that day's close vs average cost)."""
    for symbol, fills in sells.items():
        cost = _cost(lots.get(symbol, []))
        if cost is not None:
            qty = sum((f.quantity for f in fills), Decimal(0))
            price = sum((f.quantity * f.price for f in fills), Decimal(0)) / qty
            _tally(counts, "realized", price, cost)
    for symbol, held in lots.items():
        cost = _cost(held)
        if symbol in sells or cost is None:
            continue
        close = _close_on(closes, symbol, day)
        if close is None:
            counts["unpriced"] += 1
        else:
            _tally(counts, "paper", close, cost)


def _ratio(a: int, b: int) -> Decimal | None:
    return Decimal(a) / (a + b) if a + b else None


def disposition(fills: list[BookFill], closes: dict[str, list[tuple[date, Decimal]]], since: date) -> dict[str, Any]:
    """PGR, PLR and PGR / PLR over long equity sales on/after ``since`` (lots from every fill)."""
    counts = {k: 0 for k in ("realized_gains", "realized_losses", "paper_gains", "paper_losses", "unpriced")}
    lots: dict[str, list[list[Decimal]]] = {}
    equity = sorted((f for f in fills if f.contract is None and f.side in ("buy", "sell")), key=lambda f: f.filled_at)
    for day in sorted({f.filled_at.date() for f in equity}):
        todays = [f for f in equity if f.filled_at.date() == day]
        sells: dict[str, list[BookFill]] = {}
        for f in (f for f in todays if f.side == "sell"):
            sells.setdefault(f.symbol, []).append(f)
        if sells and day >= since:
            _sale_day(day, sells, lots, closes, counts)
        _apply_fills(lots, todays)
    return _disposition_numbers(counts)


def _apply_fills(lots: dict[str, list[list[Decimal]]], fills: list[BookFill]) -> None:
    for f in fills:
        if f.side == "buy":
            lots.setdefault(f.symbol, []).append([f.quantity, f.price])
        else:
            _consume(lots.get(f.symbol, []), f.quantity)


def _disposition_numbers(counts: dict[str, int]) -> dict[str, Any]:
    pgr = _ratio(counts["realized_gains"], counts["paper_gains"])
    plr = _ratio(counts["realized_losses"], counts["paper_losses"])
    q = Decimal("0.01")
    return {
        **counts,
        "pgr": None if pgr is None else format(pgr.quantize(q), "f"),
        "plr": None if plr is None else format(plr.quantize(q), "f"),
        # > 1: gains were realized more readily than losses (the disposition effect); a number, not a verdict
        "pgr_to_plr": format((pgr / plr).quantize(q), "f") if pgr is not None and plr else None,
    }


def _on_list(fill: BookFill, lists: dict[date, set[str] | None]) -> bool:
    return fill.symbol in (lists.get(fill.filled_at.date()) or set())


def _trip_split(trips: list[Trip], flagged: set[tuple[str, date]]) -> tuple[list[Trip], list[Trip]]:
    longs = [t for t in trips if t.side == "long"]
    return [t for t in longs if (t.symbol, t.opened) in flagged], [
        t for t in longs if (t.symbol, t.opened) not in flagged
    ]


def attention_buys(trips: list[Trip], fills: list[BookFill], lists: dict[date, set[str] | None]) -> dict[str, Any]:
    """Buys made on a day the symbol was on that session's attention list, and how their closed trips did
    versus the other buys' (days with no stored list are counted, not guessed)."""
    buys = [f for f in fills if f.contract is None and f.side == "buy"]
    flagged = {(f.symbol, f.filled_at.date()) for f in buys if _on_list(f, lists)}
    hot, rest = _trip_split(trips, flagged)
    return {
        "buys": len(buys),
        "attention_buys": len(flagged),
        "buys_without_a_stored_list": sum(1 for f in buys if lists.get(f.filled_at.date()) is None),
        "attention_trips": len(hot),
        "attention_trips_pnl": _money(sum((t.pnl for t in hot), Decimal(0))),
        "other_trips": len(rest),
        "other_trips_pnl": _money(sum((t.pnl for t in rest), Decimal(0))),
    }
