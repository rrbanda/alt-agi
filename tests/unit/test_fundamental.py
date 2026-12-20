"""A fundamental review copies the thesis and flags only supplied changes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import ValidationError

from alt_agi.analytics.fundamental import build_fundamental_review
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.fundamental import FundamentalThesis

_THESIS = FundamentalThesis.model_validate(
    {
        "symbol": "MSFT",
        "thesis": "The franchise still compounds free cash flow.",
        "benchmark": "SPY",
        "max_weight": "0.20",
        "reviewed_as_of": "2026-09-01",
    }
)


def _book() -> EquityBook:
    return EquityBook.model_validate(
        {
            "cash": "7500",
            "positions": [{"symbol": "MSFT", "quantity": "10", "side": "long"}],
            "fills": [],
        }
    )


def test_a_newer_filing_and_a_weight_past_the_rule_are_flagged_and_the_thesis_is_unchanged():
    review = build_fundamental_review(
        thesis=_THESIS.model_copy(update={"holding_result": Decimal("0.04"), "benchmark_result": Decimal("0.02")}),
        book=_book(),
        marks={"MSFT": Decimal("250")},
        facts={"filing": "2026-11-01", "guidance": "2026-09-01"},
    )
    assert review["thesis"] == "The franchise still compounds free cash flow."
    assert review["changed"] is True
    assert review["changes"] == ["filing"]
    assert review["weight"] == "0.25"
    assert review["weight_breach"] is True
    assert review["ahead_of_benchmark"] is True
    assert review["clean"] is False
    assert "rating" not in review


def test_a_book_that_does_not_hold_the_symbol_is_clean_and_a_missing_mark_sets_no_weight():
    empty = build_fundamental_review(
        thesis=_THESIS,
        book=EquityBook.model_validate({"cash": "10000", "positions": [], "fills": []}),
        marks={},
        facts={},
    )
    assert empty["position_open"] is False
    assert empty["clean"] is True
    assert empty["weight"] is None
    assert empty["weight_breach"] is False
    assert empty["ahead_of_benchmark"] is None


def test_a_thesis_rejects_a_rating_and_an_action():
    base = _THESIS.model_dump(mode="json")
    for extra in ("rating", "action"):
        try:
            FundamentalThesis.model_validate({**base, extra: "buy"})
        except ValidationError:
            continue
        raise AssertionError(extra)
