"""Value-level tests for the decision layer that feeds the ORB worker:
regime classification, SMA lookback, catalyst semantics, ranking features."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch

import pandas as pd
import pytest

from alt_agi.pipeline.deterministic import (
    DeterministicSkillRunner,
    _classify_catalyst_type,
    _classify_regime,
)

_SESSION = "2026-12-16"   # Wednesday
_SESSION_DT = datetime(2026, 12, 16, tzinfo=timezone.utc)


# ── Regime ────────────────────────────────────────────────────────────────────

def test_regime_direction_from_sma_trend_alone():
    """SMA50 + SMA200 votes give a direction even before the open (no gap/breadth)."""
    d, s, v = _classify_regime(
        {"spy_realized_vol_annualized": "0.15"},
        {"spy_above_sma_200": False, "spy_above_sma_50": False},
    )
    assert (d, s, v) == ("BEARISH", "UNKNOWN", "NORMAL")


def test_regime_majority_with_opening_gap_and_trend():
    d, s, _ = _classify_regime(
        {"spy_realized_vol_annualized": "0.15", "opening_gap": "0.012",
         "intraday_trend": {"consistency_ratio": "0.8"}},
        {"spy_above_sma_200": True, "spy_above_sma_50": False},
    )
    assert d == "BULLISH" and s == "TRENDING"


def test_regime_split_trend_is_neutral():
    d, _, _ = _classify_regime({}, {"spy_above_sma_200": True, "spy_above_sma_50": False})
    assert d == "NEUTRAL"


# ── Yahoo: SMA lookback + partial bar ───────────────────────────────────────

def _yf_df(n_sessions: int, last_date: str) -> pd.DataFrame:
    idx = pd.bdate_range(end=last_date, periods=n_sessions, tz="America/New_York")
    closes = [100.0 + i * 0.1 for i in range(n_sessions)]
    return pd.DataFrame(
        {"Open": closes, "High": closes, "Low": closes, "Close": closes, "Volume": [1_000_000] * n_sessions},
        index=idx,
    )


def test_sma200_computed_even_when_few_days_requested():
    from alt_agi.adapters import yahoo_finance as yf_mod

    class FakeTicker:
        def __init__(self, *_):
            pass

        def history(self, period, **_):
            # The adapter must ask for enough calendar days to cover 200+ sessions
            assert int(period.rstrip("d")) >= 280
            return _yf_df(260, "2026-12-15")

    with patch("yfinance.Ticker", FakeTicker):
        r = yf_mod._fetch_bars_sync("SPY", 10)
    assert r["bar_count"] == 10
    assert r["sma_200"] is not None and r["above_sma_200"] is True
    assert r["sma_50"] is not None


def test_todays_partial_daily_bar_is_dropped_during_session():
    from alt_agi.adapters import yahoo_finance as yf_mod

    class FakeTicker:
        def __init__(self, *_):
            pass

        def history(self, period, **_):
            return _yf_df(260, "2026-12-16")   # includes today's in-progress bar

    fake_now = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)  # 10:00 ET
    with patch("yfinance.Ticker", FakeTicker), patch.object(yf_mod, "datetime") as dt:
        dt.now.side_effect = lambda tz=None: fake_now.astimezone(tz) if tz else fake_now
        r = yf_mod._fetch_bars_sync("SPY", 10)
    assert r["latest_date"] == "2026-12-15"


# ── Catalyst classification ─────────────────────────────────────────────────

def _ctype(filings, articles=()):
    return _classify_catalyst_type(list(filings), list(articles), _SESSION_DT)[0]


def test_item_202_is_earnings_even_without_news():
    assert _ctype([{"form": "8-K", "filed_at": "2026-12-15", "items": ["2.02", "9.01"]}]) == "EARNINGS_SURPRISE"


def test_non_earnings_8k_with_known_items_is_not_earnings():
    f = [{"form": "8-K", "filed_at": "2026-12-15", "items": ["5.02"]}]
    assert _ctype(f) == "FILING_ONLY"
    news = [{"title": "Company reports quarterly results", "description": ""}]
    assert _ctype(f, news) == "NEWS_ONLY"


def test_future_filing_is_ignored_no_lookahead():
    assert _ctype([{"form": "8-K", "filed_at": "2026-12-18", "items": ["2.02"]}]) == "NONE"


def test_keywords_match_word_starts_only():
    # "corporate" must not trigger the "rate" sector keyword; "federal" not "fed"
    news = [{"title": "Corporate restructuring update", "description": "federated systems"}]
    assert _ctype([], news) == "NEWS_ONLY"


def _research_runner(filings_by_sym, earnings_by_sym):
    runner = DeterministicSkillRunner(
        base_url="http://unused", token="t",
        strategy_context={"strategy_id": "ALT-ORB-01", "environment": "paper",
                          "source_type": "PUBLIC_OBSERVATION", "installation_id": "x",
                          "session_date": _SESSION},
        session_date=_SESSION, timeout=1.0,
    )

    def fake_get(path, params=None):
        if path == "/v1/intelligence":
            return {"items": []}
        if path == "/v1/market-data/sec-filings":
            return {"available": True, "filings": filings_by_sym.get(params["symbol"], [])}
        if path == "/v1/market-data/earnings-calendar":
            return {"results": [
                {"symbol": s, "available": True, "earnings_date": d} for s, d in earnings_by_sym.items()
            ]}
        raise AssertionError(path)

    return runner, fake_get


def _run_research(filings_by_sym, earnings_by_sym, symbols):
    runner, fake_get = _research_runner(filings_by_sym, earnings_by_sym)
    with patch.object(runner, "_get", side_effect=fake_get), \
         patch.object(runner, "_post", side_effect=lambda p, b: b) as post, \
         patch("alt_agi.adapters.marketaux.MarketauxAdapter.news_for_symbols_sync",
               return_value={"available": False, "articles": []}):
        runner.run_catalyst_research(symbols)
    record = post.call_args[0][1]
    return {c["symbol"]: c for c in record["typed_output"]["catalysts"]}


def test_post_earnings_8k_is_confirmed_positive_catalyst():
    cats = _run_research(
        {"NVDA": [{"form": "8-K", "filed_at": "2026-12-15", "items": ["2.02", "9.01"], "accession_no": "0001-26-000001"}]},
        {}, ["NVDA"],
    )
    assert cats["NVDA"]["status"] == "CONFIRMED"
    assert cats["NVDA"]["catalyst_type"] == "EARNINGS_SURPRISE"


def test_earnings_due_next_session_is_conflicting():
    cats = _run_research({"AMD": []}, {"AMD": "2026-12-17"}, ["AMD"])
    assert cats["AMD"]["status"] == "CONFLICTING"


def test_non_earnings_8k_is_not_penalized():
    cats = _run_research(
        {"MSFT": [{"form": "8-K", "filed_at": "2026-12-15", "items": ["7.01"], "accession_no": "0001-26-000002"}]},
        {}, ["MSFT"],
    )
    assert cats["MSFT"]["status"] == "CONFIRMED"
    assert cats["MSFT"]["catalyst_type"] == "FILING_ONLY"


# ── Ranking features ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_missing_atr_earns_no_credit_and_atr_is_price_normalized():
    from alt_agi.api.analytics import ranking_analytics

    cands = [
        # Cheap stock: $1 ATR on $10 = 10% ATR — the most volatile
        {"symbol": "CHEAP", "atr": 1.0, "or_open": 10.0, "or_volume": 100_000},
        # Expensive stock: $5 ATR on $500 = 1% ATR — the least volatile
        {"symbol": "PRICEY", "atr": 5.0, "or_open": 500.0, "or_volume": 10_000},
        {"symbol": "NOATR", "or_open": 50.0, "or_volume": 50_000},
    ]
    r = await ranking_analytics({"candidates": cands, "weights": {"atr_pct_inverted": "1"}}, _auth=None)
    ranks = {x["symbol"]: x for x in r["rankings"]}
    assert ranks["PRICEY"]["contextual_rank"] == 1
    assert ranks["NOATR"]["normalized_features"]["atr_pct_inverted"] == 0.0

    r = await ranking_analytics({"candidates": cands, "weights": {"dollar_or_volume": "1"}}, _auth=None)
    order = [x["symbol"] for x in sorted(r["rankings"], key=lambda x: x["contextual_rank"])]
    # $5.0M (PRICEY) > $2.5M (NOATR) > $1.0M (CHEAP)
    assert order == ["PRICEY", "NOATR", "CHEAP"]


def test_earnings_due_next_trading_day_skips_holiday():
    """Session Thu 2026-12-24: next session is Mon 2026-12-28 (Christmas Fri + weekend)."""
    runner = DeterministicSkillRunner(
        base_url="http://unused", token="t",
        strategy_context={"strategy_id": "ALT-ORB-01", "environment": "paper",
                          "source_type": "PUBLIC_OBSERVATION", "installation_id": "x",
                          "session_date": "2026-12-24"},
        session_date="2026-12-24", timeout=1.0,
    )
    earnings = {"AMD": "2026-12-28", "NVDA": "2026-12-25"}

    def fake_get(path, params=None):
        if path == "/v1/intelligence":
            return {"items": []}
        if path == "/v1/market-data/sec-filings":
            return {"available": True, "filings": []}
        if path == "/v1/market-data/earnings-calendar":
            return {"results": [{"symbol": s, "available": True, "earnings_date": d}
                                for s, d in earnings.items()]}
        raise AssertionError(path)

    with patch.object(runner, "_get", side_effect=fake_get), \
         patch.object(runner, "_post", side_effect=lambda p, b: b) as post, \
         patch("alt_agi.adapters.marketaux.MarketauxAdapter.news_for_symbols_sync",
               return_value={"available": False, "articles": []}):
        runner.run_catalyst_research(["AMD", "NVDA"])
    cats = {c["symbol"]: c for c in post.call_args[0][1]["typed_output"]["catalysts"]}
    assert cats["AMD"]["status"] == "CONFLICTING"      # earnings before next trading session
    assert cats["NVDA"]["status"] != "CONFLICTING"     # Dec 25 is a holiday, not "next session"
