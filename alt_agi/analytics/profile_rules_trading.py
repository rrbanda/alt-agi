"""Profile rules about trading risk: loss limit, stand-down names, events, macro prints, options."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from alt_agi.analytics.profile_facts import day_realized_pnl, equity_longs, money
from alt_agi.analytics.profile_rule_kit import WARN, CheckInputs, held_symbols, no_book, result
from alt_agi.contracts import profile as p
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.profile_check import RuleResult
from alt_agi.market_calendar import ET, next_trading_day, previous_trading_day


def _loss_limit(rule: p.LossLimitRule, x: CheckInputs) -> list[RuleResult]:
    if x.book is None:
        return [no_book(rule.kind)]
    today = [f for f in x.book.fills if f.filled_at.astimezone(ET).date() == x.on]
    pnl, unmatched = day_realized_pnl(today)
    values = {"realized_pnl": money(pnl), "limit": money(rule.amount)}
    if unmatched:
        return [
            result(
                rule.kind,
                "unknown",
                f"Exits without a same-day entry: {', '.join(unmatched)}; the day's realized P&L is incomplete.",
                symbols=unmatched,
                values=values,
            )
        ]
    if pnl <= -rule.amount:
        return [
            result(
                rule.kind,
                "breach",
                f"Realized P&L {money(pnl)} is past the {money(rule.amount)} daily loss limit.",
                values=values,
            )
        ]
    if pnl <= -rule.amount * WARN:
        return [
            result(
                rule.kind, "attention", f"Realized P&L {money(pnl)} is close to the daily loss limit.", values=values
            )
        ]
    return [result(rule.kind, "ok", f"Realized P&L {money(pnl)} is inside the daily loss limit.", values=values)]


def _stand_down(rule: p.StandDownNamesRule, x: CheckInputs) -> list[RuleResult]:
    prior = previous_trading_day(x.on)
    triggers, unknown = [], []
    for symbol in rule.symbols:
        why = []
        if symbol not in x.facts.halted or symbol not in x.facts.filings:
            unknown.append(symbol)
        if x.facts.halted.get(symbol):
            why.append("halted")
        if x.facts.next_earnings(symbol, x.on) == x.on:
            why.append("earnings today")
        if any(prior < d <= x.on for d, _ in x.facts.filings.get(symbol, [])):
            why.append("new SEC filing")
        if why:
            triggers.append(f"{symbol} ({', '.join(why)})")
    if triggers:
        return [
            result(
                rule.kind,
                "breach",
                "Stand down: " + "; ".join(triggers) + ".",
                symbols=list(rule.symbols),
                sources=["nasdaq halts", "yfinance earnings", "SEC EDGAR"],
            )
        ]
    if unknown:
        return [result(rule.kind, "unknown", f"Halt / filing facts missing for {', '.join(unknown)}.", symbols=unknown)]
    return [
        result(rule.kind, "ok", "No halt, earnings or new filing on the stand-down names.", symbols=list(rule.symbols))
    ]


def _flat_into_events(rule: p.FlatIntoEventsRule, x: CheckInputs) -> list[RuleResult]:
    if x.book is None:
        return [no_book(rule.kind)]
    held = held_symbols(x.book)
    horizon = x.on + timedelta(days=rule.within_days)
    hits, unknown = [], []
    if "earnings" in rule.events:
        for symbol in held:
            nxt = x.facts.next_earnings(symbol, x.on + timedelta(days=1))
            if not x.facts.earnings_known(symbol):
                unknown.append(symbol)
            elif nxt is not None and nxt <= horizon:
                hits.append(f"{symbol} reports {nxt.isoformat()}")
    if "macro" in rule.events and held:
        if x.facts.macro is None:
            unknown.append("macro calendar")
        else:
            hits += [f"{e.title} {e.day.isoformat()}" for e in x.facts.macro if x.on < e.day <= horizon]
    if hits:
        return [
            result(
                rule.kind,
                "breach",
                "Positions are open into: " + "; ".join(hits) + ".",
                symbols=held,
                sources=["yfinance earnings", "Fed/BLS/BEA calendars"],
            )
        ]
    if unknown:
        return [result(rule.kind, "unknown", f"Event facts missing for {', '.join(unknown)}.", symbols=unknown)]
    return [result(rule.kind, "ok", "No open position runs into a covered event.", symbols=held)]


def _macro_blackout(rule: p.MacroBlackoutRule, x: CheckInputs) -> list[RuleResult]:
    if x.facts.macro is None:
        return [result(rule.kind, "unknown", "The macro calendar could not be fetched.")]
    nxt = next_trading_day(x.on)
    prints = [e for e in x.facts.macro if e.day == nxt]
    if not prints:
        return [result(rule.kind, "ok", f"No scheduled macro print on {nxt.isoformat()}.")]
    windows = [f"{e.title} {e.time_et or '?'} ET (+/-{rule.minutes} min)" for e in prints]
    return [
        result(
            rule.kind,
            "attention",
            f"Stand aside on {nxt.isoformat()}: " + "; ".join(windows) + ".",
            sources=["Fed/BLS/BEA calendars"],
        )
    ]


def _covered_calls(rule: p.CoveredCallsOnlyRule, x: CheckInputs) -> list[RuleResult]:
    if x.book is None:
        return [no_book(rule.kind)]
    shares = {pos.symbol: pos.quantity for pos in equity_longs(x.book)}
    short_calls: dict[str, Decimal] = {}
    for pos in x.book.positions:
        if pos.contract is not None and pos.contract.right == "call" and pos.side == "short":
            short_calls[pos.symbol] = short_calls.get(pos.symbol, Decimal(0)) + pos.quantity * pos.contract.multiplier
    naked = {s: n - shares.get(s, Decimal(0)) for s, n in short_calls.items() if shares.get(s, Decimal(0)) < n}
    if naked:
        names = ", ".join(f"{s} short {n} shares uncovered" for s, n in naked.items())
        return [result(rule.kind, "breach", f"Uncovered calls: {names}.", symbols=sorted(naked))]
    return [result(rule.kind, "ok", "Every short call is covered by shares held.", symbols=sorted(short_calls))]


def _premium_paid(book: EquityBook) -> tuple[Decimal, list[str]]:
    """Premium paid (buy_to_open fills) for the long options still held, and the contracts with no fill."""
    held = sorted(
        {pos.contract.occ_symbol for pos in book.positions if pos.contract is not None and pos.side == "long"}
    )
    paid, missing = Decimal(0), []
    for occ in held:
        fills = [
            f for f in book.fills if f.contract is not None and f.contract.occ_symbol == occ and f.side == "buy_to_open"
        ]
        if not fills:
            missing.append(occ)
        paid += sum((f.price * f.quantity * f.contract.multiplier for f in fills if f.contract), Decimal(0))
    return paid, missing


def _premium_budget(rule: p.PremiumBudgetRule, x: CheckInputs) -> list[RuleResult]:
    if x.book is None:
        return [no_book(rule.kind)]
    paid, missing = _premium_paid(x.book)
    values = {"premium_paid": money(paid), "budget": money(rule.amount)}
    if missing:
        return [result(rule.kind, "unknown", f"No opening fill on the book for {', '.join(missing)}.", values=values)]
    if paid > rule.amount:
        return [
            result(
                rule.kind,
                "breach",
                f"Premium paid {money(paid)} is over the {money(rule.amount)} budget.",
                values=values,
            )
        ]
    status = "attention" if paid > rule.amount * WARN else "ok"
    return [result(rule.kind, status, f"Premium paid {money(paid)} of the {money(rule.amount)} budget.", values=values)]
