"""Compare this month's contributions and holdings with the stored plan.

A withdrawal is not a contribution. The check adds no symbol of its own.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.retirement import PlanCheck, RetirementPlan


def build_plan_check(
    *,
    plan: RetirementPlan,
    book: EquityBook | None,
    as_of: date,
) -> dict[str, Any]:
    """Return the stored typed output for the calendar month of ``as_of``."""
    received = _received(book, as_of)
    held = _held(book)
    planned = set(plan.symbols)
    outside = sorted(held - planned)
    unheld = sorted(planned - held)
    shortfall = plan.contribution - received
    if shortfall < 0:
        shortfall = Decimal(0)
    on_plan = shortfall == 0 and not outside and not unheld
    check = PlanCheck(
        contribution=_num(plan.contribution),
        received=_num(received),
        shortfall=_num(shortfall),
        outside_plan=outside,
        unheld=unheld,
        on_plan=on_plan,
        clean=on_plan,
    )
    return check.model_dump(mode="json")


def _received(book: EquityBook | None, as_of: date) -> Decimal:
    if book is None:
        return Decimal(0)
    month = (as_of.year, as_of.month)
    return sum(
        (
            row.amount
            for row in book.cash_flows
            if row.kind == "contribution" and (row.occurred_on.year, row.occurred_on.month) == month
        ),
        Decimal(0),
    )


def _held(book: EquityBook | None) -> set[str]:
    if book is None:
        return set()
    return {row.symbol for row in book.positions if row.contract is None and row.side == "long" and row.quantity > 0}


def _num(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"
