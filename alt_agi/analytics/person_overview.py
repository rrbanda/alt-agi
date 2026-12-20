"""One person's pots together (pure; no I/O): combined holdings across pots — a name under each pot's
limit can still be large in total — and, per pot, the drawdown trigger the person stated next to what
their current holdings actually did over the window (stated vs revealed risk)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from alt_agi.analytics.profile_facts import Facts, equity_longs, mark, money, pct
from alt_agi.analytics.profile_plan import holdings_drawdown
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.profile import PersonaProfile


def _pot_values(book: EquityBook, facts: Facts, on: date) -> tuple[dict[str, Decimal], list[str]]:
    values: dict[str, Decimal] = {}
    missing = []
    for position in equity_longs(book):
        price = mark(position, facts, on)
        if price is None:
            missing.append(position.symbol)
        else:
            values[position.symbol] = values.get(position.symbol, Decimal(0)) + position.quantity * price
    return values, missing


def _pot(profile: PersonaProfile, book: EquityBook | None, facts: Facts, on: date) -> dict[str, Any]:
    values, missing = _pot_values(book, facts, on) if book else ({}, [])
    cash = book.cash if book else Decimal(0)
    plan = profile.plan
    window = plan.drawdown_window_sessions if plan else 63
    max_weight = profile.rule("max_weight")
    return {
        "strategy_id": profile.strategy_id,
        "label": profile.label or profile.persona,
        "value": money(cash + sum(values.values(), Decimal(0))),
        "cash": money(cash),
        "holdings": {s: money(v) for s, v in sorted(values.items())},
        "unpriced": missing,
        "max_weight_pct": pct(max_weight.max_pct) if max_weight is not None else None,  # type: ignore[union-attr]
        "stated_drawdown_trigger_pct": pct(plan.drawdown_trigger_pct) if plan and plan.drawdown_trigger_pct else None,
        "revealed": holdings_drawdown(book, facts, on, window) if book else None,
    }


def overview(pots: list[tuple[PersonaProfile, EquityBook | None]], facts: Facts, on: date) -> dict[str, Any]:
    rows = [_pot(p, b, facts, on) for p, b in pots]
    total = sum((Decimal(r["value"]) for r in rows), Decimal(0))
    combined: dict[str, dict[str, Any]] = {}
    for r in rows:
        for symbol, value in r["holdings"].items():
            entry = combined.setdefault(symbol, {"value": Decimal(0), "pots": []})
            entry["value"] += Decimal(value)
            entry["pots"].append(r["strategy_id"])
    names = [
        {"symbol": s, "value": money(e["value"]), "pots": e["pots"],
         "weight_of_all_pots_pct": pct(e["value"] * 100 / total) if total > 0 else None}
        for s, e in sorted(combined.items(), key=lambda kv: -kv[1]["value"])
    ]  # fmt: skip
    return {
        "total_value": money(total),
        "pots": rows,
        "combined": names,
        "in_several_pots": [n["symbol"] for n in names if len(n["pots"]) > 1],
        "data_gaps": sorted(set(facts.gaps)),
    }
