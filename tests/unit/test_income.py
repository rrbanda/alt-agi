"""Income review sums dollars per share. It does not divide by a price."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from alt_agi.analytics.income import build_income_review
from alt_agi.contracts.income import IncomePolicy

_AS_OF = date(2026, 12, 18)
_POLICY = IncomePolicy.model_validate({"symbol": "KO", "min_annual_payout": "2"})


def test_payouts_inside_the_year_sum_and_a_shortfall_is_a_breach():
    review = build_income_review(
        policy=_POLICY,
        as_of=_AS_OF,
        payouts=[
            {"ex_date": "2026-03-01", "amount": "0.50"},
            {"ex_date": "2026-06-01", "amount": "0.50"},
            {"ex_date": "2025-06-01", "amount": "5"},
        ],
    )
    assert review["trailing_payout"] == "1"
    assert review["payouts"] == [
        {"ex_date": "2026-03-01", "amount": "0.5"},
        {"ex_date": "2026-06-01", "amount": "0.5"},
    ]
    assert review["breach"] is True
    assert review["clean"] is False
    assert "yield" not in review


def test_a_payout_that_meets_the_minimum_is_clean_and_the_module_does_not_price_a_yield():
    met = IncomePolicy.model_validate({"symbol": "KO", "min_annual_payout": "1"})
    review = build_income_review(
        policy=met,
        as_of=_AS_OF,
        payouts=[{"ex_date": "2026-03-01", "amount": "0.5"}, {"ex_date": "2026-09-01", "amount": "0.5"}],
    )
    assert review["trailing_payout"] == "1"
    assert review["clean"] is True
    text = (Path(__file__).parents[2] / "alt_agi/analytics/income.py").read_text()
    assert "yield" not in text
