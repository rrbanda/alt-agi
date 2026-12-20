"""Sum trailing payouts. Do not divide by a price.

A payout whose ex-date is inside the trailing year counts. Older ones do not.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from alt_agi.contracts.income import IncomePolicy, IncomeReview, Payout


def build_income_review(
    *,
    policy: IncomePolicy,
    as_of: date,
    payouts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return the stored typed output. ``trailing_payout`` is dollars per share."""
    start = as_of - timedelta(days=365)
    kept = [
        Payout(ex_date=date.fromisoformat(str(item["ex_date"])), amount=_num(Decimal(str(item["amount"]))))
        for item in payouts
        if start <= date.fromisoformat(str(item["ex_date"])) <= as_of
    ]
    total = sum((Decimal(row.amount) for row in kept), Decimal(0))
    breach = total < policy.min_annual_payout
    review = IncomeReview(
        symbol=policy.symbol,
        payouts=kept,
        trailing_payout=_num(total),
        minimum=_num(policy.min_annual_payout),
        breach=breach,
        clean=not breach,
    )
    return review.model_dump(mode="json")


def _num(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"
