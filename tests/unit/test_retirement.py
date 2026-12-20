"""A month is on plan when the contribution arrived and the book holds the plan's symbols."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from alt_agi.analytics.retirement import build_plan_check
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.retirement import RetirementPlan

_PLAN = RetirementPlan.model_validate({"contribution": "500", "symbols": ["VTI", "BND"]})
_AS_OF = date(2026, 12, 18)


def _book(received: str = "500", extra: str | None = None) -> EquityBook:
    positions = [
        {"symbol": "VTI", "quantity": "10", "side": "long"},
        {"symbol": "BND", "quantity": "10", "side": "long"},
    ]
    if extra is not None:
        positions.append({"symbol": extra, "quantity": "1", "side": "long"})
    return EquityBook.model_validate(
        {
            "cash": "500",
            "positions": positions,
            "fills": [],
            "cash_flows": [
                {"flow_id": "c1", "kind": "contribution", "amount": received, "occurred_on": "2026-12-02"},
                {"flow_id": "old", "kind": "contribution", "amount": "500", "occurred_on": "2026-11-02"},
                {"flow_id": "w1", "kind": "withdrawal", "amount": "20", "occurred_on": "2026-12-10"},
            ],
        }
    )


def test_a_matching_contribution_and_the_plan_symbols_are_on_plan():
    check = build_plan_check(plan=_PLAN, book=_book(), as_of=_AS_OF)
    assert check["received"] == "500"
    assert check["shortfall"] == "0"
    assert check["outside_plan"] == []
    assert check["unheld"] == []
    assert check["on_plan"] is True
    assert check["clean"] is True


def test_a_short_contribution_and_an_extra_holding_are_off_plan():
    short = build_plan_check(plan=_PLAN, book=_book(received="400"), as_of=_AS_OF)
    assert short["shortfall"] == "100"
    assert short["on_plan"] is False
    extra = build_plan_check(plan=_PLAN, book=_book(extra="ARKK"), as_of=_AS_OF)
    assert extra["outside_plan"] == ["ARKK"]
    assert extra["on_plan"] is False
    assert "recommended" not in extra


def test_a_book_without_cash_flows_still_validates_and_an_order_is_rejected():
    book = EquityBook.model_validate({"cash": "1", "positions": [], "fills": []})
    assert book.cash_flows == []
    with pytest.raises(ValidationError):
        EquityBook.model_validate(
            {
                "cash": "1",
                "positions": [],
                "fills": [],
                "cash_flows": [{"flow_id": "x", "kind": "order", "amount": "1", "occurred_on": "2026-12-01"}],
            }
        )
