"""Option exposure and the premium cycle use the contract on the book."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from alt_agi.analytics.option_book import build_option_exposure, build_premium_cycle
from alt_agi.contracts.book import EquityBook

_AS_OF = date(2026, 12, 18)
_CALL = {
    "occ_symbol": "AAPL270115C00190000",
    "underlying": "AAPL",
    "expiry": "2027-01-15",
    "right": "call",
    "strike": "190",
    "multiplier": 100,
}


def _book(positions: list[dict], fills: list[dict] | None = None) -> EquityBook:
    return EquityBook.model_validate({"cash": "10000", "positions": positions, "fills": fills or []})


def test_premium_paid_is_price_times_quantity_times_multiplier_and_a_later_event_is_dropped():
    book = _book(
        positions=[{"symbol": "AAPL", "quantity": "1", "side": "long", "contract": _CALL}],
        fills=[
            {
                "fill_id": "o1",
                "symbol": "AAPL",
                "side": "buy_to_open",
                "quantity": "1",
                "price": "2.5",
                "filled_at": "2026-12-16T15:00:00Z",
                "contract": _CALL,
            }
        ],
    )
    exposure = build_option_exposure(
        book=book,
        as_of=_AS_OF,
        premium_limit=Decimal("200"),
        events=[
            {"label": "earnings", "date": "2027-01-10"},
            {"label": "after", "date": "2027-02-01"},
        ],
    )
    assert exposure["lines"][0]["premium"] == "250"
    assert exposure["premium_at_risk"] == "250"
    assert exposure["breached"] is True
    assert exposure["events_inside_expiration"] == [{"label": "earnings", "event_date": "2027-01-10"}]
    assert exposure["clean"] is False
    assert "strike_choice" not in exposure


def test_no_long_option_is_clean_and_the_modules_do_not_mention_greeks():
    exposure = build_option_exposure(book=None, as_of=_AS_OF, premium_limit=Decimal("2000"), events=[])
    assert exposure["clean"] is True
    text = "\n".join(
        path.read_text()
        for path in (
            Path(__file__).parents[2] / "alt_agi/analytics/option_book.py",
            Path(__file__).parents[2] / "alt_agi/contracts/option_book.py",
        )
    )
    assert "implied_vol" not in text
    assert "delta" not in text


def test_an_uncovered_short_call_is_not_clean_and_a_covered_call_with_no_event_is():
    naked = _book(
        positions=[
            {"symbol": "AAPL", "quantity": "50", "side": "long"},
            {"symbol": "AAPL", "quantity": "1", "side": "short", "contract": _CALL},
        ]
    )
    open_cycle = build_premium_cycle(
        book=naked,
        as_of=_AS_OF,
        events=[{"label": "earnings", "date": "2027-01-10"}],
    )
    assert open_cycle["lines"][0]["assignment_shares"] == "100"
    assert open_cycle["lines"][0]["uncovered_call"] is True
    assert open_cycle["blocked"] is True
    assert open_cycle["clean"] is False

    covered = _book(
        positions=[
            {"symbol": "AAPL", "quantity": "100", "side": "long"},
            {"symbol": "AAPL", "quantity": "1", "side": "short", "contract": _CALL},
        ]
    )
    quiet = build_premium_cycle(book=covered, as_of=_AS_OF, events=[])
    assert quiet["lines"][0]["uncovered_call"] is False
    assert quiet["blocked"] is False
    assert quiet["clean"] is True
