"""Build an index-futures session template from the profile rule and given prints.

No network call and no model call. The cash window is 09:30-16:00 US/Eastern.
The overnight starts at 18:00 US/Eastern on the previous calendar date.
Prints outside that span are ignored. This does not run the equity premarket scan.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.futures_session import ClosedWindow, FuturesSession, SessionWindow

_ET = ZoneInfo("America/New_York")
_OVERNIGHT_OPEN = time(18, 0)
_CASH_OPEN = time(9, 30)
_CASH_CLOSE = time(16, 0)


def build_futures_session(
    *,
    root: str,
    session_date: date,
    blackout_minutes: int | None,
    prints: list[dict[str, Any]],
    book: EquityBook | None,
) -> dict[str, Any]:
    """Return the stored typed output for one futures root and one cash date."""
    overnight_start = _at(session_date - timedelta(days=1), _OVERNIGHT_OPEN)
    cash_open = _at(session_date, _CASH_OPEN)
    cash_close = _at(session_date, _CASH_CLOSE)
    closed = _closed(prints, overnight_start, cash_close, blackout_minutes)
    held = book.positions if book is not None else []
    fills = book.fills if book is not None else []
    open_position = any(row.symbol == root for row in held)
    traded = any(
        fill.symbol == root and overnight_start <= fill.filled_at.astimezone(_ET) <= cash_close for fill in fills
    )
    session = FuturesSession(
        root=root,
        session_date=session_date,
        windows=[
            SessionWindow(label="overnight", start=overnight_start, end=cash_open),
            SessionWindow(label="cash", start=cash_open, end=cash_close),
        ],
        closed_windows=closed,
        cash_open_closed=any(window.start <= cash_open <= window.end for window in closed),
        position_open=open_position,
        traded=traded,
        clean=not open_position and not traded,
    )
    return session.model_dump(mode="json")


def _at(day: date, clock: time) -> datetime:
    return datetime.combine(day, clock, tzinfo=_ET)


def _instant(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        msg = "a macro print time must be timezone-aware"
        raise ValueError(msg)
    return parsed.astimezone(_ET)


def _closed(
    prints: list[dict[str, Any]],
    span_start: datetime,
    span_end: datetime,
    blackout_minutes: int | None,
) -> list[ClosedWindow]:
    if not blackout_minutes:
        return []
    span = timedelta(minutes=blackout_minutes)
    windows: list[ClosedWindow] = []
    for item in prints:
        at = _instant(item["at"])
        if not span_start <= at <= span_end:
            continue
        windows.append(ClosedWindow(label=str(item["label"]), start=at - span, end=at + span))
    return windows
