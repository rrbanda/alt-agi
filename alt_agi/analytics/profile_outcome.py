"""Gross P&L of one profile decision from fills already stored on the equity book.

Long actions (buy, sell) pair buys with sells. Short actions (sell_short, buy_to_cover)
pair short sales with covers. A declined decision is a closed outcome of zero. Fills
outside the window are ignored. Missing fills leave the outcome open, with no P&L.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from alt_agi.contracts.book import BookFill, EquityBook
from alt_agi.contracts.journal import ProfileDecision

_ET = ZoneInfo("America/New_York")
_LONG = frozenset({"buy", "sell"})
_PAIR = {
    "buy": ("buy", "sell"),
    "sell": ("buy", "sell"),
    "sell_short": ("sell_short", "buy_to_cover"),
    "buy_to_cover": ("sell_short", "buy_to_cover"),
}


def _et_day(value: datetime) -> date:
    return value.astimezone(_ET).date()


def _money(value: Decimal) -> str:
    return format(value, "f")


def _open(window_start: date, window_end: date, fills: list[str], reason: str) -> dict[str, Any]:
    return {
        "status": "open",
        "realized_pnl": None,
        "fills_used": fills,
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "as_of": window_start.isoformat(),
        "clean": False,
        "reason": reason,
    }


def _closed(pnl: Decimal, fills: list[str], window_start: date, window_end: date, as_of: date) -> dict[str, Any]:
    return {
        "status": "closed",
        "realized_pnl": _money(pnl),
        "fills_used": fills,
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "as_of": as_of.isoformat(),
        "clean": pnl == 0,
        "reason": "computed from stored fills",
    }


def _window_fills(
    book: EquityBook,
    symbol: str,
    window_start: date,
    window_end: date,
    claimed: set[str] | None,
) -> list[BookFill]:
    used = claimed or set()
    return [
        fill
        for fill in book.fills
        if fill.symbol == symbol and fill.fill_id not in used and window_start <= _et_day(fill.filled_at) <= window_end
    ]


def _take(fills: list[BookFill], quantity: Decimal) -> tuple[Decimal, Decimal, list[str]] | None:
    """FIFO cost and quantity. None when the fills do not cover ``quantity``."""
    left = quantity
    cash = Decimal(0)
    used: list[str] = []
    for fill in fills:
        if left <= 0:
            break
        take = min(left, fill.quantity)
        cash += take * fill.price
        left -= take
        used.append(fill.fill_id)
    if left > 0:
        return None
    return cash, quantity, used


def score_outcome(
    decision: ProfileDecision,
    book: EquityBook,
    window_start: date,
    window_end: date,
    claimed: set[str] | None = None,
) -> dict[str, Any]:
    """The outcome of ``decision`` over the window. Open when the round trip is incomplete.

    ``claimed`` holds fill ids already used by an earlier decision. Those fills are not used again.
    """
    if decision.action == "declined":
        closed = _closed(Decimal(0), [], window_start, window_end, window_start)
        closed["reason"] = "declined; no fill"
        return closed
    entry_side, exit_side = _PAIR[decision.side]
    in_window = _window_fills(book, decision.symbol, window_start, window_end, claimed)
    entries = sorted((f for f in in_window if f.side == entry_side), key=lambda f: f.filled_at)
    exits = sorted((f for f in in_window if f.side == exit_side), key=lambda f: f.filled_at)
    quantity = decision.quantity or Decimal(0)
    bought = _take(entries, quantity)
    sold = _take(exits, quantity)
    if bought is None or sold is None:
        return _open(
            window_start, window_end, [f.fill_id for f in in_window], "fills for this decision are not in the book"
        )
    entry_cash, _, entry_ids = bought
    exit_cash, _, exit_ids = sold
    pnl = exit_cash - entry_cash if decision.side in _LONG else entry_cash - exit_cash
    as_of = max(_et_day(f.filled_at) for f in in_window if f.fill_id in {*entry_ids, *exit_ids})
    return _closed(pnl, entry_ids + exit_ids, window_start, window_end, as_of)


def score_payloads(
    decision_payload: Any,
    book_payload: Any,
    link: dict[str, Any],
    claimed: set[str] | None = None,
) -> dict[str, Any]:
    """Score stored JSON. A payload that does not validate stays open and unscored."""
    start = date.fromisoformat(str(link["window_start"]))
    end = date.fromisoformat(str(link["window_end"]))
    try:
        decision = ProfileDecision.model_validate(decision_payload)
        book = EquityBook.model_validate(book_payload)
    except (ValidationError, ValueError, TypeError):
        return _open(start, end, [], "the decision or the book could not be read")
    scored = score_outcome(decision, book, start, end, claimed)
    if claimed is not None and scored["status"] == "closed":
        claimed.update(scored["fills_used"])
    return scored


def profile_verdict(outcomes: list[dict[str, Any]], *, today: str) -> dict[str, Any]:
    """Score closed outcomes whose window has ended. A still-open window does not hide them."""
    if not outcomes:
        return {
            "verdict": "COLLECTING",
            "closed": 0,
            "open_excluded": 0,
            "realized_pnl": None,
            "reason": "The outcome window is still open.",
        }
    ended = [row for row in outcomes if str(row.get("window_end")) < today]
    closed = [row for row in ended if row.get("status") == "closed" and row.get("realized_pnl") is not None]
    open_n = len(outcomes) - len(closed)
    if not closed:
        reason = (
            "The outcome window is still open."
            if not ended
            else "Open outcomes are excluded until the book has the fills."
        )
        return {
            "verdict": "COLLECTING",
            "closed": 0,
            "open_excluded": open_n,
            "realized_pnl": None,
            "reason": reason,
        }
    total = sum((Decimal(str(row["realized_pnl"])) for row in closed), Decimal(0))
    return {
        "verdict": "SCORED",
        "closed": len(closed),
        "open_excluded": open_n,
        "realized_pnl": format(total, "f"),
        "reason": "Scored from closed outcomes whose window has ended.",
    }
