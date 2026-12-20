"""Fetch the public facts one profile check needs, from alt-agi's providers (no person types them).

Only the facts the profile's rules and open ideas need are fetched: closes (marks, trend,
invalidation), next earnings dates, trailing dividends, new SEC filings, halt status and the
macro calendar — through the same adapters as ``/v1/market-data/*`` (Yahoo, SEC EDGAR, Nasdaq,
Fed / BLS / BEA / Census). A failed fetch is a named gap (``Facts.gaps``), never "none".
Providers are injectable for tests.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from alt_agi.analytics.profile_facts import Facts, MacroEvent
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.journal import ProfileIdea
from alt_agi.contracts.profile import PersonaProfile


async def _closes(symbols: list[str], days: int, on: date) -> dict[str, Any]:
    from alt_agi.services import market_data  # noqa: PLC0415

    return await market_data.daily_bars(",".join(symbols), days, on + timedelta(days=1))


async def _filings(symbol: str) -> dict[str, Any]:
    from alt_agi.services import market_data  # noqa: PLC0415

    return await market_data.sec_filings(symbol, "8-K,10-Q,10-K,6-K,20-F", 20)


def _earnings(symbol: str) -> dict[str, Any]:
    from alt_agi.adapters import yahoo_events  # noqa: PLC0415

    return yahoo_events.earnings_dates(symbol)


def _dividends(symbol: str) -> dict[str, Any]:
    from alt_agi.adapters import yahoo_events  # noqa: PLC0415

    return yahoo_events.dividends_1y(symbol)


def _halts() -> dict[str, Any]:
    from alt_agi.adapters import nasdaq_public  # noqa: PLC0415

    return nasdaq_public.fetch_halts()


def _macro() -> list[dict[str, Any]]:
    from alt_agi.adapters import econ_calendar  # noqa: PLC0415

    return econ_calendar.fetch_all_macro()


@dataclass(frozen=True)
class FactProviders:
    closes: Callable[[list[str], int, date], Awaitable[dict[str, Any]]] = _closes
    filings: Callable[[str], Awaitable[dict[str, Any]]] = _filings
    earnings: Callable[[str], dict[str, Any]] = _earnings
    dividends: Callable[[str], dict[str, Any]] = _dividends
    halts: Callable[[], dict[str, Any]] = _halts
    macro: Callable[[], list[dict[str, Any]]] = _macro


@dataclass
class _Need:
    closes: set[str]
    earnings: set[str]
    dividends: set[str]
    filings: set[str]
    halts: set[str]
    macro: bool
    lookback: int


def _plan_lookback(profile: PersonaProfile) -> int:
    """Sessions of closes the person's drawdown trigger looks back over (0: no trigger)."""
    plan = profile.plan
    return plan.drawdown_window_sessions if plan is not None and plan.drawdown_trigger_pct is not None else 0


def _needs(profile: PersonaProfile, book: EquityBook | None, ideas: list[ProfileIdea]) -> _Need:
    held = {pos.symbol for pos in book.positions} if book is not None else set()
    open_ideas = {i.symbol for i in ideas if i.status == "open"}
    need = _Need(
        closes=held | open_ideas,
        earnings=set(open_ideas),
        dividends=set(),
        filings=set(open_ideas),
        halts=set(),
        macro=False,
        lookback=5,
    )
    need.lookback = max(need.lookback, _plan_lookback(profile))
    for rule in profile.rules:
        if rule.kind == "stand_down_names":
            need.earnings |= set(rule.symbols)
            need.filings |= set(rule.symbols)
            need.halts |= set(rule.symbols)
        elif rule.kind == "flat_into_events":
            need.earnings |= held if "earnings" in rule.events else set()
            need.macro |= "macro" in rule.events
        elif rule.kind == "macro_blackout":
            need.macro = True
        elif rule.kind == "min_income":
            need.dividends |= held
        elif rule.kind == "target_allocation":
            need.closes |= set(rule.targets)
        elif rule.kind == "trend_filter":
            need.closes.add(rule.symbol)
            need.lookback = max(need.lookback, rule.lookback_sessions)
    return need


def _dec(value: Any) -> Decimal | None:
    try:
        out = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return out if out.is_finite() else None


async def _fill_closes(facts: Facts, need: _Need, on: date, providers: FactProviders) -> None:
    if not need.closes:
        return
    days = int(need.lookback * 1.5) + 10  # calendar slack for weekends / holidays
    data = await providers.closes(sorted(need.closes), days, on)
    for symbol in sorted(need.closes):
        row = (data.get("symbols") or {}).get(symbol) or {}
        pairs = [
            (date.fromisoformat(str(d)[:10]), _dec(c))
            for d, c in zip(row.get("dates") or [], row.get("closes") or [], strict=False)
        ]
        series = sorted((d, c) for d, c in pairs if c is not None and c > 0)
        if row.get("available") and series:
            facts.closes[symbol] = series
        else:
            facts.gaps.append(f"close:{symbol}")
    facts.sources["closes"] = "yfinance"


async def _fill_per_symbol(facts: Facts, need: _Need, providers: FactProviders) -> None:
    async def earnings(symbol: str) -> None:
        res = await asyncio.to_thread(providers.earnings, symbol)
        if res.get("available"):
            facts.earnings[symbol] = [date.fromisoformat(d) for d in res.get("dates") or []]
        else:
            facts.gaps.append(f"earnings:{symbol}")

    async def dividends(symbol: str) -> None:
        res = await asyncio.to_thread(providers.dividends, symbol)
        if res.get("available"):
            facts.dividends[symbol] = [
                (date.fromisoformat(r["ex_date"]), Decimal(str(r["amount"]))) for r in res.get("dividends") or []
            ]
        else:
            facts.gaps.append(f"dividends:{symbol}")

    async def filings(symbol: str) -> None:
        res = await providers.filings(symbol)
        if res.get("available") or res.get("filings"):
            facts.filings[symbol] = sorted(
                (date.fromisoformat(str(f["filed_at"])[:10]), str(f.get("form")))
                for f in res.get("filings") or []
                if f.get("filed_at")
            )
        else:
            facts.gaps.append(f"filings:{symbol}")

    jobs = [earnings(s) for s in sorted(need.earnings)] + [dividends(s) for s in sorted(need.dividends)]
    jobs += [filings(s) for s in sorted(need.filings)]
    await asyncio.gather(*jobs)
    facts.sources.update({"earnings": "yfinance", "dividends": "yfinance", "filings": "SEC EDGAR"})


async def _fill_halts(facts: Facts, symbols: set[str], providers: FactProviders) -> None:
    from alt_agi.adapters.nasdaq_public import halt_status  # noqa: PLC0415

    res = await asyncio.to_thread(providers.halts)
    facts.sources["halts"] = "nasdaq trade halts"
    if not res.get("available"):
        facts.gaps += [f"halt:{s}" for s in sorted(symbols)]
        return
    now = datetime.now().astimezone()
    for symbol in symbols:  # halted now, or halted and resumed today
        facts.halted[symbol] = halt_status(res["halts"], symbol, now).get("status") in ("HALTED", "RESUMED_TODAY")


async def _fill_macro(facts: Facts, providers: FactProviders) -> None:
    sources = await asyncio.to_thread(providers.macro)
    facts.sources["macro"] = "Fed / BLS / BEA / Census calendars"
    if not any(src.get("available") for src in sources):
        facts.gaps.append("macro:calendar")
        return
    events = [e for src in sources if src.get("available") for e in src.get("events") or [] if e.get("date")]
    facts.macro = sorted(
        (MacroEvent(date.fromisoformat(e["date"]), e.get("time_et"), str(e.get("title"))) for e in events),
        key=lambda m: (m.day, m.time_et or ""),
    )


async def gather_facts(
    profile: PersonaProfile,
    book: EquityBook | None,
    ideas: list[ProfileIdea],
    on: date,
    providers: FactProviders | None = None,
) -> Facts:
    """The public facts this profile's rules and open ideas need for session ``on``."""
    providers = providers or FactProviders()
    need = _needs(profile, book, ideas)
    facts = Facts()
    await _fill_closes(facts, need, on, providers)
    await _fill_per_symbol(facts, need, providers)
    if need.halts:
        await _fill_halts(facts, need.halts, providers)
    if need.macro:
        await _fill_macro(facts, providers)
    return facts


async def fetch_closes(symbols: set[str], sessions: int, on: date, providers: FactProviders | None = None) -> Facts:
    """Closes only (the person overview): ``sessions`` of history per symbol, gaps named."""
    facts = Facts()
    need = _Need(closes=set(symbols), earnings=set(), dividends=set(), filings=set(), halts=set(), macro=False,
                 lookback=sessions)  # fmt: skip
    await _fill_closes(facts, need, on, providers or FactProviders())
    return facts
