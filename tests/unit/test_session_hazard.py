"""A discretionary session hazard is computed from stored fills and given facts."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from alt_agi.analytics.session_hazard import build_session_hazard
from alt_agi.contracts.book import EquityBook

_SESSION = date(2026, 12, 18)


def _book() -> EquityBook:
    return EquityBook.model_validate(
        {
            "cash": "10000",
            "positions": [],
            "fills": [
                {
                    "fill_id": "b",
                    "symbol": "MSFT",
                    "side": "buy",
                    "quantity": "10",
                    "price": "100",
                    "filled_at": "2026-12-18T15:00:00Z",
                },
                {
                    "fill_id": "s",
                    "symbol": "MSFT",
                    "side": "sell",
                    "quantity": "10",
                    "price": "90",
                    "filled_at": "2026-12-18T16:00:00Z",
                },
            ],
        }
    )


def test_a_loss_past_the_limit_stands_the_session_down():
    hazard = build_session_hazard(
        session_date=_SESSION,
        book=_book(),
        loss_limit=Decimal("50"),
        hard_stops=(),
        facts=[{"symbol": "MSFT", "halt": False, "earnings_today": False, "filing_since_prior_close": False}],
    )
    assert hazard["day_pnl"] == "-100"
    assert hazard["loss_limit_breached"] is True
    assert hazard["stand_down"] is True
    assert hazard["clean"] is False


def test_a_hard_stop_name_with_earnings_stands_down_and_a_clean_book_is_a_no_op():
    hazard = build_session_hazard(
        session_date=_SESSION,
        book=EquityBook.model_validate({"cash": "10000", "positions": [], "fills": []}),
        loss_limit=Decimal("500"),
        hard_stops=("AAPL",),
        facts=[{"symbol": "AAPL", "halt": False, "earnings_today": True, "filing_since_prior_close": False}],
    )
    assert hazard["stand_down"] is True
    assert hazard["loss_limit_breached"] is False
    assert hazard["clean"] is True
    assert hazard["symbols"] == [
        {
            "symbol": "AAPL",
            "halt": False,
            "earnings_today": True,
            "filing_since_prior_close": False,
            "hard_stop": True,
        }
    ]


def test_earnings_on_a_name_that_is_not_a_hard_stop_does_not_stand_down():
    hazard = build_session_hazard(
        session_date=_SESSION,
        book=None,
        loss_limit=Decimal("500"),
        hard_stops=("AAPL",),
        facts=[{"symbol": "MSFT", "earnings_today": True}],
    )
    assert hazard["stand_down"] is False
    assert hazard["day_pnl"] == "0"
    assert hazard["clean"] is False
