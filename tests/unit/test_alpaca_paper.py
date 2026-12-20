"""A paper account becomes a book. Holdings are not dropped, and no order is sent."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from alt_agi.adapters.alpaca_paper import BookUnreadable, book_from_paper, is_paper_host

_CALL = "AAPL270115C00190000"


def test_a_mark_is_kept_and_a_plain_option_buy_is_not_turned_into_an_open():
    book = book_from_paper(
        {"cash": "1000"},
        [{"asset_class": "us_equity", "symbol": "AAPL", "qty": "10", "side": "long", "current_price": "190"}],
        [
            {
                "id": "f1",
                "symbol": _CALL,
                "side": "buy",
                "qty": "1",
                "price": "2.5",
                "transaction_time": "2026-12-18T15:00:00Z",
            }
        ],
    )
    assert book.positions[0].mark == Decimal("190")
    assert book.fills == []


def test_a_listed_option_and_its_opening_fill_are_stored():
    book = book_from_paper(
        {"cash": "500"},
        [{"asset_class": "us_option", "symbol": _CALL, "qty": "1", "side": "long", "current_price": "2.5"}],
        [
            {
                "id": "o1",
                "symbol": _CALL,
                "side": "buy_to_open",
                "qty": "1",
                "price": "2.5",
                "transaction_time": "2026-12-16T15:00:00Z",
            }
        ],
    )
    assert book.positions[0].symbol == "AAPL"
    assert book.positions[0].contract is not None
    assert book.positions[0].contract.right == "call"
    assert book.fills[0].side == "buy_to_open"


def test_a_crypto_holding_is_not_dropped_from_the_book():
    with pytest.raises(BookUnreadable, match="crypto"):
        book_from_paper(
            {"cash": "1"},
            [{"asset_class": "crypto", "symbol": "BTCUSD", "qty": "1", "side": "long"}],
            [],
        )


def test_only_the_paper_host_is_accepted_and_the_client_has_no_order_path():
    assert is_paper_host("https://paper-api.alpaca.markets")
    assert not is_paper_host("https://api.alpaca.markets")
    text = Path(__file__).parents[2].joinpath("alt_agi/adapters/alpaca_paper.py").read_text()
    assert "/v2/orders" not in text
