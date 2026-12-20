"""The person's drawdown plan, shown back when their own trigger is hit (pure; no I/O).

The current equity holdings, at constant quantities, valued at each fetched close over the person's
window: when the latest value is at least their ``drawdown_trigger_pct`` below the window's high, the
check carries a ``plan:drawdown`` result (attention) so the review shows them their plan in their words.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from alt_agi.analytics.profile_facts import Facts, equity_longs, money, pct
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.profile import ProfilePlan
from alt_agi.contracts.profile_check import RuleResult

RULE = "plan:drawdown"


def _basket(book: EquityBook, facts: Facts, on: date, window: int) -> list[tuple[date, Decimal]] | None:
    longs = equity_longs(book)
    series = {p.symbol: {d: c for d, c in facts.closes.get(p.symbol, []) if d <= on} for p in longs}
    if not longs or any(not s for s in series.values()):
        return None
    days = sorted(set.intersection(*(set(s) for s in series.values())))[-window:]
    return [(d, sum((p.quantity * series[p.symbol][d] for p in longs), Decimal(0))) for d in days]


def plan_results(plan: ProfilePlan | None, book: EquityBook | None, facts: Facts, on: date) -> list[RuleResult]:
    if plan is None or plan.drawdown_trigger_pct is None:
        return []
    if book is None or not equity_longs(book):
        return [RuleResult(rule=RULE, status="ok", summary="No stock holdings to measure a drawdown on.")]
    values = _basket(book, facts, on, plan.drawdown_window_sessions)
    if not values:
        return [RuleResult(rule=RULE, status="unknown", summary="Closes for the holdings could not be fetched.")]
    peak_day, peak = max(values, key=lambda v: v[1])
    now = values[-1][1]
    drawdown = (peak - now) * 100 / peak if peak > 0 else Decimal(0)
    nums: dict[str, str | None] = {"drawdown_pct": pct(drawdown), "peak_value": money(peak), "value": money(now),
            "trigger_pct": pct(plan.drawdown_trigger_pct), "peak_date": peak_day.isoformat()}  # fmt: skip
    symbols = sorted({p.symbol for p in equity_longs(book)})
    if drawdown >= plan.drawdown_trigger_pct:
        return [
            RuleResult(
                rule=RULE,
                status="attention",
                summary=f"Your holdings are {pct(drawdown)}% below their {peak_day.isoformat()} high "
                f"(your trigger: {pct(plan.drawdown_trigger_pct)}%) — your drawdown plan applies.",
                symbols=symbols,
                values=nums,
                sources=["yfinance close"],
            )
        ]
    summary = f"Holdings {pct(drawdown)}% below their window high; your trigger is {pct(plan.drawdown_trigger_pct)}%."
    return [
        RuleResult(rule=RULE, status="ok", summary=summary, symbols=symbols, values=nums, sources=["yfinance close"])
    ]


def holdings_drawdown(book: EquityBook, facts: Facts, on: date, window: int) -> dict[str, str | None] | None:
    """The current holdings' value path over the window: the deepest peak-to-trough fall and today's
    distance from the high (percent), or None without closes."""
    values = _basket(book, facts, on, window)
    if not values:
        return None
    peak, worst = Decimal(0), Decimal(0)
    for _, value in values:
        peak = max(peak, value)
        if peak > 0:
            worst = max(worst, (peak - value) * 100 / peak)
    high = max(v for _, v in values)
    now = values[-1][1]
    return {
        "max_drawdown_pct": pct(worst),
        "below_high_pct": pct((high - now) * 100 / high) if high > 0 else None,
        "from": values[0][0].isoformat(),
        "to": values[-1][0].isoformat(),
    }
