"""Profile rules about the portfolio: weights, targets, income, trend, contributions, household."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from alt_agi.analytics.profile_facts import equity_longs, long_weights, money, pct
from alt_agi.analytics.profile_rule_kit import CheckInputs, no_book, result
from alt_agi.contracts import profile as p
from alt_agi.contracts.profile_check import RuleResult


def _max_weight(rule: p.MaxWeightRule, x: CheckInputs) -> list[RuleResult]:
    if x.book is None:
        return [no_book(rule.kind)]
    weights, missing = long_weights(x.book, x.facts, x.on)
    if missing:
        return [result(rule.kind, "unknown", f"No price for {', '.join(missing)}.", symbols=missing)]
    if equity_longs(x.book) and not weights:
        symbols = sorted({pos.symbol for pos in equity_longs(x.book)})
        return [
            result(
                rule.kind,
                "unknown",
                "The book value is not positive, so a weight cannot be measured.",
                symbols=symbols,
            )
        ]
    over = {s: w for s, w in weights.items() if w > rule.max_pct}
    values = {s: pct(w) for s, w in sorted(weights.items())}
    if over:
        names = ", ".join(f"{s} {pct(w)}%" for s, w in over.items())
        return [
            result(
                rule.kind,
                "breach",
                f"Above the {pct(rule.max_pct)}% maximum weight: {names}.",
                symbols=sorted(over),
                values=values,
                sources=["yfinance close"],
            )
        ]
    return [result(rule.kind, "ok", f"Every holding is at or under {pct(rule.max_pct)}% of the book.", values=values)]


def _target_allocation(rule: p.TargetAllocationRule, x: CheckInputs) -> list[RuleResult]:
    if x.book is None:
        return [no_book(rule.kind)]
    weights, missing = long_weights(x.book, x.facts, x.on)
    if missing:
        return [result(rule.kind, "unknown", f"No price for {', '.join(missing)}.", symbols=missing)]
    drift = {s: weights.get(s, Decimal(0)) - t for s, t in rule.targets.items()}
    extra = {s: w for s, w in weights.items() if s not in rule.targets}
    outside = {s: d for s, d in drift.items() if abs(d) > rule.band_pct} | {
        s: w for s, w in extra.items() if w > rule.band_pct
    }
    values = {f"{s}_weight": pct(weights.get(s, Decimal(0))) for s in sorted({*rule.targets, *weights})}
    if outside:
        names = ", ".join(f"{s} {'+' if d > 0 else ''}{pct(d)} pts" for s, d in outside.items())
        return [
            result(
                rule.kind,
                "attention",
                f"Outside the +/-{pct(rule.band_pct)} pt band: {names}.",
                symbols=sorted(outside),
                values=values,
                sources=["yfinance close"],
            )
        ]
    return [result(rule.kind, "ok", "Every sleeve is inside its band.", values=values)]


def _min_income(rule: p.MinIncomeRule, x: CheckInputs) -> list[RuleResult]:
    if x.book is None:
        return [no_book(rule.kind)]
    start = x.on - timedelta(days=365)
    income, missing = Decimal(0), []
    for pos in equity_longs(x.book):
        if pos.symbol not in x.facts.dividends:
            missing.append(pos.symbol)
            continue
        per_share = sum((a for d, a in x.facts.dividends[pos.symbol] if start < d <= x.on), Decimal(0))
        income += per_share * pos.quantity
    values = {"trailing_income": money(income), "minimum": money(rule.annual_amount)}
    if missing:
        return [
            result(
                rule.kind, "unknown", f"No dividend history for {', '.join(missing)}.", symbols=missing, values=values
            )
        ]
    status = "ok" if income >= rule.annual_amount else "attention"
    verb = "meets" if status == "ok" else "is below"
    return [
        result(
            rule.kind,
            status,
            f"Trailing-year dividends on current holdings {money(income)} {verb} the "
            f"{money(rule.annual_amount)} minimum.",
            values=values,
            sources=["yfinance dividends"],
        )
    ]


def _trend_filter(rule: p.TrendFilterRule, x: CheckInputs) -> list[RuleResult]:
    series = [c for d, c in x.facts.closes.get(rule.symbol, []) if d <= x.on]
    if len(series) < rule.lookback_sessions + 1:
        return [
            result(
                rule.kind,
                "unknown",
                f"Fewer than {rule.lookback_sessions + 1} daily closes for {rule.symbol}.",
                symbols=[rule.symbol],
            )
        ]
    window = series[-(rule.lookback_sessions + 1) :]
    ret = (window[-1] / window[0] - 1) * 100
    values = {"trailing_return_pct": pct(ret), "threshold_pct": pct(rule.min_return_pct)}
    if ret > rule.min_return_pct:
        return [
            result(
                rule.kind,
                "ok",
                f"Stay: {rule.symbol} {pct(ret)}% over {rule.lookback_sessions} sessions.",
                symbols=[rule.symbol],
                values=values,
                sources=["yfinance close"],
            )
        ]
    return [
        result(
            rule.kind,
            "attention",
            f"Rotate: {rule.symbol} {pct(ret)}% over {rule.lookback_sessions} sessions "
            f"is not above {pct(rule.min_return_pct)}%.",
            symbols=[rule.symbol],
            values=values,
            sources=["yfinance close"],
        )
    ]


def _contribution_plan(rule: p.ContributionPlanRule, x: CheckInputs) -> list[RuleResult]:
    if x.book is None:
        return [no_book(rule.kind)]
    month = sum(
        (
            f.amount
            for f in x.book.cash_flows
            if f.kind == "contribution" and (f.occurred_on.year, f.occurred_on.month) == (x.on.year, x.on.month)
        ),
        Decimal(0),
    )
    values = {"contributed_this_month": money(month), "plan": money(rule.monthly_amount)}
    if month >= rule.monthly_amount:
        return [
            result(
                rule.kind,
                "ok",
                f"Contributed {money(month)} this month (plan {money(rule.monthly_amount)}).",
                values=values,
            )
        ]
    return [
        result(
            rule.kind,
            "attention",
            f"Contributed {money(month)} of the {money(rule.monthly_amount)} monthly plan.",
            values=values,
        )
    ]


def _household(rule: p.HouseholdRule, x: CheckInputs) -> list[RuleResult]:
    missing = [m for m in rule.members if x.member_checks.get(m) is None]
    dirty = [m for m in rule.members if (c := x.member_checks.get(m)) is not None and not c.get("clean")]
    if dirty:
        return [result(rule.kind, "attention", f"Members needing a look: {', '.join(dirty)}.", symbols=[])]
    if missing:
        return [result(rule.kind, "unknown", f"No check stored today for {', '.join(missing)}.")]
    return [result(rule.kind, "ok", f"All {len(rule.members)} member checks are clean.")]
