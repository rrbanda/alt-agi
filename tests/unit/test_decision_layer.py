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
    d, st, _ = _classify_regime(
        {"spy_realized_vol_annualized": "0.15", "opening_gap": "0.004"},   # +0.4% gap votes
        {"spy_above_sma_200": True, "spy_above_sma_50": False, "spy_adx_14": "27.5"},
    )
    assert d == "BULLISH" and st == "TRENDING"


def test_regime_structure_from_daily_adx():
    assert _classify_regime({}, {"spy_adx_14": "15"})[1] == "RANGING"
    assert _classify_regime({}, {"spy_adx_14": "22"})[1] == "TRENDING"
    assert _classify_regime({}, {})[1] == "UNKNOWN"


def test_adx_trend_vs_chop():
    from alt_agi.analytics.technical import adx
    up = [100 + i for i in range(60)]
    trend = adx([x + 0.5 for x in up], [x - 0.5 for x in up], up)
    zz = [100 + (1 if i % 2 else -1) for i in range(60)]
    chop = adx([x + 0.5 for x in zz], [x - 0.5 for x in zz], zz)
    assert float(trend[-1]) > 90 and float(chop[-1]) < 10
    assert trend[26].is_nan() and not trend[27].is_nan()     # first value at 2*14-1


def _regime_runner():
    return DeterministicSkillRunner(
        base_url="http://unused", token="t",
        strategy_context={"strategy_id": "ALT-ORB-01", "environment": "paper",
                          "source_type": "PAPER_ACTUAL", "installation_id": "x",
                          "session_date": _SESSION},
        session_date=_SESSION, timeout=1.0,
    )


def _regime_get(existing_items):
    up = [str(500 + i) for i in range(60)]

    def fake_get(path, params=None):
        if path == "/v1/intelligence":
            return {"items": existing_items}
        if path == "/v1/market-data/regime-inputs":
            return {"spy_available": True, "spy_returns": ["0.001"] * 9, "spy_latest_close": "559",
                    "spy_above_sma_50": True, "spy_above_sma_200": True, "vix_latest_close": "15"}
        if path == "/v1/market-data/daily":
            return {"symbols": {"SPY": {"highs": [str(float(x) + 1) for x in up],
                                        "lows": [str(float(x) - 1) for x in up], "closes": up}}}
        if path == "/v1/market-data/intraday":
            return {"bars": []}
        raise AssertionError(path)
    return fake_get


def test_premarket_regime_is_public_and_refreshed_at_open():
    runner = _regime_runner()
    pre = datetime(2026, 12, 16, 13, 30, tzinfo=timezone.utc)   # 08:30 ET
    with patch.object(runner, "_get", side_effect=_regime_get([])), \
         patch.object(runner, "_post", side_effect=lambda p, b: {"spy_realized_vol_annualized": "0.12"}
                      if p == "/v1/analytics/market" else b) as post, \
         patch("alt_agi.pipeline.deterministic._now_utc", return_value=pre):
        runner.run_market_regime()
    rec = [c[0][1] for c in post.call_args_list if c[0][0] == "/v1/intelligence"][0]
    assert rec["metrics"]["regime_phase"] == "premarket"
    assert rec["context"]["environment"] == "public"
    assert rec["typed_output"]["direction"] == "BULLISH"       # SMA50 + SMA200 + EMA20
    assert rec["typed_output"]["structure"] == "TRENDING"      # steady uptrend → high ADX

    runner2 = _regime_runner()
    opn = datetime(2026, 12, 16, 14, 36, tzinfo=timezone.utc)  # 09:36 ET
    with patch.object(runner2, "_get", side_effect=_regime_get([rec])), \
         patch.object(runner2, "_post", side_effect=lambda p, b: {"spy_realized_vol_annualized": "0.12"}
                      if p == "/v1/analytics/market" else b) as post2, \
         patch("alt_agi.pipeline.deterministic._now_utc", return_value=opn):
        runner2.run_market_regime()
    rec2 = [c[0][1] for c in post2.call_args_list if c[0][0] == "/v1/intelligence"][0]
    assert rec2["supersedes_id"] == rec["intelligence_id"]
    assert rec2["intelligence_id"].endswith("-open")
    assert rec2["metrics"]["regime_phase"] == "regular"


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


def test_upcoming_earnings_are_not_penalized():
    """The strategy is flat 15 min before the close: earnings after today's close or
    tomorrow carry no position risk, so they must not be marked CONFLICTING."""
    cats = _run_research({"AMD": []}, {"AMD": "2026-12-17"}, ["AMD"])
    assert cats["AMD"]["status"] != "CONFLICTING"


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


@pytest.mark.parametrize("accepted_at,fresh", [
    # Session Mon 2026-12-28; prior trading day is Thu 12-24 (Christmas Fri + weekend)
    ("2026-12-24T21:05:00Z", True),    # 16:05 ET Thu, after the prior close
    ("2026-12-28T12:00:00Z", True),    # 07:00 ET session morning (BMO)
    ("2026-12-24T15:00:00Z", False),   # 10:00 ET Thu, during the prior session
    ("2026-12-28T15:00:00Z", False),   # 10:00 ET session day, after the open
])
def test_earnings_freshness_window_uses_acceptance_time_and_calendar(accepted_at, fresh):
    from alt_agi.pipeline.deterministic import _is_fresh_for_session
    f = {"form": "8-K", "filed_at": accepted_at[:10], "items": ["2.02"], "accepted_at": accepted_at}
    assert _is_fresh_for_session(f, "2026-12-28") is fresh


def test_stale_earnings_8k_is_not_todays_catalyst():
    """A 2.02 accepted three days ago does not explain today's gap."""
    cats = _run_research(
        {"NVDA": [{"form": "8-K", "filed_at": "2026-12-13", "items": ["2.02"],
                   "accepted_at": "2026-12-13T21:05:00Z", "accession_no": "0001-26-000009"}]},
        {}, ["NVDA"],
    )
    assert cats["NVDA"]["catalyst_type"] != "EARNINGS_SURPRISE"


def test_item_302_offering_is_negative_catalyst():
    cats = _run_research(
        {"XYZ": [{"form": "8-K", "filed_at": "2026-12-15", "items": ["3.02", "9.01"],
                  "accession_no": "0001-26-000010"}]},
        {}, ["XYZ"],
    )
    assert cats["XYZ"]["status"] == "CONFLICTING"
    assert cats["XYZ"]["catalyst_type"] == "OFFERING"


@pytest.mark.parametrize("title,expected", [
    ("XYZ announces $50M registered direct offering", "OFFERING"),
    ("XYZ prices public offering of common stock", "OFFERING"),
    ("FDA issues complete response letter for XYZ drug", "BEARISH_NEWS"),
    ("XYZ misses estimates, lowers guidance", "BEARISH_NEWS"),
    ("XYZ receives FDA approval for lead candidate", "REGULATORY_EVENT"),
    ("Analyst upgrades XYZ to outperform", "ANALYST_ACTION"),
])
def test_news_direction(title, expected):
    assert _ctype([], [{"title": title, "description": ""}]) == expected


def test_percentile_normalization_resists_outliers():
    """One extreme RVOL must not compress every other candidate toward 0."""
    from alt_agi.analytics.ranking import min_max_normalize, percentile_normalize
    rvol = [1.2, 1.5, 2.0, 60.0]
    mm = [float(x) for x in min_max_normalize(rvol)]
    pc = [float(x) for x in percentile_normalize(rvol)]
    assert mm[2] < 0.02                       # min-max squashes 2.0x RVOL to ~0
    assert pc == pytest.approx([0.0, 1 / 3, 2 / 3, 1.0])
    assert [float(x) for x in percentile_normalize([3, 3, 1])] == pytest.approx([0.75, 0.75, 0.0])


def test_published_regime_returns_stored_record_not_post_ack():
    """Ranking reads regime/catalyst typed_output: a fresh publish must return the
    stored record, not the {created, intelligence_id} POST acknowledgement."""
    runner = _regime_runner()
    stored = {"intelligence_id": "market-regime-2026-12-16", "typed_output": {"direction": "BEARISH"}}
    with patch.object(runner, "_get", return_value=stored):
        out = runner._stored({"created": True, "intelligence_id": "market-regime-2026-12-16"},
                             {"intelligence_id": "market-regime-2026-12-16", "typed_output": {"direction": "X"}})
    assert out["typed_output"]["direction"] == "BEARISH" and out["created"] is True


def test_edgar_acceptance_time_is_true_utc_real_filing():
    """Pinned to a real filing: NVDA 8-K 0001045810-26-000088 (Item 2.02). EDGAR's index
    page shows Accepted 2026-11-17 16:20:51 (ET); submissions JSON reports
    acceptanceDateTime 2026-11-17T21:20:51.000Z — genuine UTC. After the close on
    Nov 17, so it is fresh for the Nov 18 session and not for Nov 17."""
    from alt_agi.pipeline.deterministic import _is_fresh_for_session
    f = {"form": "8-K", "filed_at": "2026-11-17", "items": ["2.02", "9.01"],
         "accepted_at": "2026-11-17T21:20:51.000Z"}
    assert _is_fresh_for_session(f, "2026-11-18") is True
    assert _is_fresh_for_session(f, "2026-11-17") is False


@pytest.mark.parametrize("rv,vix,label,expected", [
    ("0.1629", "25.4", "HIGH", "VIX override (VIX 25.4 > 25; realized-vol band NORMAL)"),
    ("0.30", "18", "HIGH", "realized-vol band HIGH"),
    ("0.15", "18", "NORMAL", "realized-vol band NORMAL"),
])
def test_volatility_rule_is_named_in_regime_record(rv, vix, label, expected):
    """A live agent review found volatility=HIGH unexplained by the record's text when the
    VIX>25 override fired; the record now names the rule applied."""
    from alt_agi.pipeline.deterministic import _volatility_rule
    assert _volatility_rule(rv, vix, label) == expected
