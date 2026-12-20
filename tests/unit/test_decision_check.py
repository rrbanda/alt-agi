"""The book as it would be after a considered trade (pure)."""

from datetime import date
from decimal import Decimal

from alt_agi.analytics.decision_check import book_after, changes, idea_after
from alt_agi.contracts.book import BookPosition, EquityBook
from alt_agi.contracts.decision_check import ConsideredAction

BOOK = EquityBook(cash=Decimal(1000), positions=[BookPosition(symbol="MSFT", quantity=Decimal(10), side="long")])


def test_a_buy_adds_the_position_and_spends_cash_at_the_price():
    after = book_after(BOOK, ConsideredAction(symbol="MSFT", side="buy", quantity=Decimal(5)), Decimal(100))
    assert after is not None and after.cash == Decimal(500)
    assert [(p.symbol, p.quantity) for p in after.positions] == [("MSFT", Decimal(15))]


def test_a_sell_of_everything_closes_it_and_no_quantity_changes_nothing():
    after = book_after(BOOK, ConsideredAction(symbol="MSFT", side="sell", quantity=Decimal(10)), Decimal(100))
    assert after is not None and after.positions == [] and after.cash == Decimal(2000)
    assert book_after(BOOK, ConsideredAction(symbol="NVDA", side="buy"), Decimal(1)) is BOOK


def test_an_opening_trade_carries_an_idea_and_a_sell_does_not():
    on = date(2026, 12, 21)
    ideas = idea_after([], ConsideredAction(symbol="NVDA", side="buy", hold_until=date(2027, 1, 30)), on)
    assert ideas[0].thesis == "(no written reason yet)" and ideas[0].hold_until == date(2027, 1, 30)
    assert idea_after([], ConsideredAction(symbol="NVDA", side="sell"), on) == []


def test_changes_list_what_got_worse_first():
    before = {"results": [{"rule": "max_weight", "status": "ok", "symbols": [], "summary": "ok"}]}
    after = {"results": [
        {"rule": "max_weight", "status": "breach", "symbols": ["NVDA"], "summary": "over"},
        {"rule": "idea:NVDA:earnings_in_hold", "status": "attention", "symbols": ["NVDA"], "summary": "reports"},
    ]}  # fmt: skip
    assert [(c.rule, c.before, c.after) for c in changes(before, after, "NVDA")] == [
        ("max_weight", "ok", "breach"),
        ("idea:NVDA:earnings_in_hold", None, "attention"),
    ]
