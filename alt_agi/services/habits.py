"""Targeted feedback for one pot (owner only, read-only): round trips from the stored book's fills
over a window, holding times of winners vs losers, turnover, and per-rule results while a rule was
breached vs not — from the pot's own records. Never a recommendation."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from alt_agi.analytics.habits import adherence, attention_buys, disposition, holding, round_trips, turnover
from alt_agi.market_calendar import is_trading_day, previous_trading_day, session_date_et
from alt_agi.services.attention import SOURCE as ATTENTION_SOURCE
from alt_agi.services.attention import scan_symbols
from alt_agi.services.pot_changes import pot_for_read
from alt_agi.services.principals import enforce_record_access
from alt_agi.services.profile_checks import latest_check, stored_book_and_ideas
from alt_agi.services.profile_facts import fetch_closes

_CENT = Decimal("0.01")
_SOURCE = {"paper": "PAPER_ACTUAL", "live": "LIVE_ACTUAL"}
NOT_MEASURED = [
    "costs: fills carry no commissions or fees, so turnover cost is not computed",
    "disposition counts positions held in this pot's book only; days without a fetched close are `unpriced`",
    f"attention list = {ATTENTION_SOURCE}; buys on days with no stored scan are counted, not classified",
]


def _window(on: date, days: int) -> list[date]:
    day = on if is_trading_day(on) else previous_trading_day(on)
    out = [day]
    while len(out) < days:
        out.append(previous_trading_day(out[-1]))
    return sorted(out)


async def _closes(fills: list[Any], window_days: int, on: date) -> dict[str, Any]:
    symbols = {f.symbol for f in fills if f.contract is None}
    return (await fetch_closes(symbols, window_days + 5, on)).closes if symbols else {}


async def _lists(fills: list[Any]) -> dict[date, set[str] | None]:
    return {d: await scan_symbols(d) for d in sorted({f.filled_at.date() for f in fills if f.side == "buy"})}


async def _checks(profile: Any, days: list[date]) -> dict[date, dict[str, Any]]:
    out = {}
    for day in days:
        row = await latest_check(profile.strategy_id, profile.environment, day)
        if row is not None:
            out[day] = row.get("typed_output") or {}
    return out


async def habits_report(principal: Any, strategy_id: str, window_days: int) -> dict[str, Any]:
    profile = await pot_for_read(principal, strategy_id)
    enforce_record_access(principal, _SOURCE.get(profile.environment), profile.environment)
    days = _window(date.fromisoformat(session_date_et()), window_days)
    book, _ = await stored_book_and_ideas(profile)
    fills = [f for f in (book.fills if book else []) if days[0] <= f.filled_at.date() <= days[-1]]
    trips = round_trips(fills)
    all_fills = book.fills if book else []
    closes = await _closes(all_fills, window_days, days[-1]) if fills else {}
    checks = await _checks(profile, days)
    rules = [str(r.kind) for r in profile.rules]
    return {
        "strategy_id": profile.strategy_id,
        "pot_label": profile.label or profile.persona,
        "window": [days[0].isoformat(), days[-1].isoformat()],
        "checks_stored": len(checks),
        "holding": holding(trips),
        "turnover": turnover(fills),
        "disposition": disposition(all_fills, closes, days[0]),
        "attention": attention_buys(trips, fills, await _lists(fills)),
        "adherence": adherence(trips, checks, rules),
        "trips": [
            {
                "symbol": t.symbol,
                "side": t.side,
                "quantity": str(t.quantity),
                "opened": t.opened.isoformat(),
                "closed": t.closed.isoformat(),
                "days": t.days,
                "pnl": format(t.pnl.quantize(_CENT), "f"),
            }
            for t in trips[-50:]
        ],
        "not_measured": NOT_MEASURED,
        "notice": "From your own records only — what happened, not what to do.",
    }
