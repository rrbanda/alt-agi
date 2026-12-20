"""Targeted feedback from a pot's own fills and checks (pure)."""

from datetime import UTC, date, datetime
from decimal import Decimal

from alt_agi.analytics.habits import adherence, holding, round_trips, turnover
from alt_agi.contracts.book import BookFill


def _f(fid: str, sym: str, side: str, qty: int, price: int, day: int) -> BookFill:
    return BookFill(fill_id=fid, symbol=sym, side=side, quantity=Decimal(qty), price=Decimal(price),
                    filled_at=datetime(2026, 12, day, 15, tzinfo=UTC))  # fmt: skip


FILLS = [
    _f("1", "AAPL", "buy", 10, 100, 1), _f("2", "AAPL", "sell", 10, 90, 11),     # loser held 10 days
    _f("3", "MSFT", "buy", 5, 400, 2), _f("4", "MSFT", "sell", 2, 420, 4),       # winner, partial, 2 days
    _f("5", "MSFT", "sell", 3, 410, 7),                                          # winner, 5 days
    _f("6", "TSLA", "sell_short", 4, 200, 3), _f("7", "TSLA", "buy_to_cover", 4, 190, 4),  # short winner
]  # fmt: skip


def test_round_trips_match_fifo_lots_long_and_short():
    trips = round_trips(FILLS)
    assert [(t.symbol, t.side, str(t.quantity), t.days, str(t.pnl)) for t in trips] == [
        ("MSFT", "long", "2", 2, "40"), ("TSLA", "short", "4", 1, "40"), ("MSFT", "long", "3", 5, "30"),
        ("AAPL", "long", "10", 10, "-100"),
    ]  # fmt: skip


def test_losers_held_longer_than_winners_shows_as_a_ratio():
    h = holding(round_trips(FILLS))
    assert (h["wins"], h["losses"], h["realized_pnl"]) == (3, 1, "10.00")
    assert h["avg_days_held_wins"] == "2.7" and h["avg_days_held_losses"] == "10.0"
    assert h["loss_to_win_holding_ratio"] == "3.70"
    assert turnover(FILLS) == {"fills": 7, "traded_value": "7530.00"}


def test_adherence_splits_results_by_a_breach_while_held():
    checks = {
        date(2026, 12, 5): {"results": [{"rule": "max_weight", "status": "breach", "symbols": ["AAPL"]}]},
        date(2026, 12, 6): {"results": [{"rule": "idea:AAPL:invalidation", "status": "breach", "symbols": ["AAPL"]}]},
    }
    rows = {r["rule"]: r for r in adherence(round_trips(FILLS), checks, ["max_weight", "loss_limit"])}
    assert rows["max_weight"]["trips_while_breached"] == 1 and rows["max_weight"]["pnl_while_breached"] == "-100.00"
    assert rows["max_weight"]["pnl_without_breach"] == "110.00"
    assert rows["loss_limit"]["trips_while_breached"] == 0 and rows["idea"]["trips_while_breached"] == 1
