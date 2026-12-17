"""Deterministic pipeline: prior-session features, trading-day filing window, wording.

D1: the opening gap's previous close (and every daily-bar feature) must come from bars
    dated strictly before the session date, even when the provider already carries the
    session's own partial bar.
D2: the catalyst filing window is NYSE trading days (window and text agree); NONE_FOUND
    resting on SEC EDGAR alone has capped confidence + a limitation.
D3: regime limitations never claim the agent tier may supersede; TIMING states when.
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

import pandas as pd
import pytest

from alt_agi.adapters import marketaux as mx
from alt_agi.pipeline.deterministic import (
    FILING_WINDOW_SESSIONS,
    SINGLE_LEG_NONE_CONFIDENCE,
    DeterministicSkillRunner,
    _filing_age_sessions,
    _prior_bars,
    _prior_close,
    _regime_timing_note,
)

_SESSION = "2026-12-16"   # Wednesday


def _runner(session=_SESSION):
    return DeterministicSkillRunner(
        base_url="http://unused", token="t",
        strategy_context={"strategy_id": "ALT-ORB-01", "environment": "paper",
                          "source_type": "PAPER_ACTUAL", "installation_id": "x",
                          "session_date": session},
        session_date=session, timeout=1.0,
    )


# ── D1: adapter ───────────────────────────────────────────────────────────────

def _df_through(last_date: str, n: int = 260):
    idx = pd.bdate_range(end=last_date, periods=n, tz="America/New_York")
    closes = [100.0 + i for i in range(n)]
    return pd.DataFrame({"Open": closes, "High": closes, "Low": closes, "Close": closes,
                         "Volume": [1_000_000] * n}, index=idx)


def test_before_excludes_session_bar_regardless_of_wall_clock():
    from alt_agi.adapters import yahoo_finance as yf_mod

    class FakeTicker:
        def __init__(self, *_):
            pass

        def history(self, period, **_):
            return _df_through("2026-12-17")      # carries the session bar and a later one

    # 17:00 ET — after the close, the wall-clock rule would keep today's bar
    fake_now = datetime(2026, 12, 16, 22, 0, tzinfo=timezone.utc)
    with patch("yfinance.Ticker", FakeTicker), patch.object(yf_mod, "datetime") as dt:
        dt.now.side_effect = lambda tz=None: fake_now.astimezone(tz) if tz else fake_now
        r = yf_mod._fetch_bars_sync("SPY", 10, datetime(2026, 12, 16).date())
    assert r["latest_date"] == "2026-12-15"
    assert all(d < _SESSION for d in r["dates"])
    assert len(r["returns"]) == 9                 # returns/vol/SMA from prior bars only


# ── D1: pipeline ──────────────────────────────────────────────────────────────

def test_prior_close_never_uses_a_bar_dated_on_or_after_session():
    assert _prior_close({"spy_latest_close": "600", "spy_latest_date": "2026-12-15"}, _SESSION) == "600"
    assert _prior_close({"spy_latest_close": "597", "spy_latest_date": _SESSION}, _SESSION) is None
    assert _prior_close({}, _SESSION) is None


def test_prior_bars_drops_session_partial_bar():
    sym = {"dates": ["2026-12-14", "2026-12-15", _SESSION], "highs": ["1", "2", "3"],
           "lows": ["1", "2", "3"], "closes": ["10", "11", "9"]}
    assert _prior_bars(sym, _SESSION) == (["1", "2"], ["1", "2"], ["10", "11"])


def _regime_get(captured, *, latest_date="2026-12-15", latest_close="600"):
    up = [str(500 + i) for i in range(60)]

    def fake_get(path, params=None):
        captured.setdefault(path, params)
        if path == "/v1/intelligence":
            return {"items": []}
        if path == "/v1/market-data/regime-inputs":
            return {"spy_available": True, "spy_returns": ["0.001"] * 9,
                    "spy_latest_close": latest_close, "spy_latest_date": latest_date,
                    "spy_above_sma_50": True, "spy_above_sma_200": True, "vix_latest_close": "15"}
        if path == "/v1/market-data/daily":
            return {"symbols": {"SPY": {"highs": up, "lows": up, "closes": up}}}
        if path == "/v1/market-data/intraday":
            return {"bars": [{"t": f"{_SESSION}T14:30:00Z", "o": "603", "c": "604"}]}
        raise AssertionError(path)
    return fake_get


def _run_regime(now, **kw):
    captured: dict = {}
    runner = _runner()
    with patch.object(runner, "_get", side_effect=_regime_get(captured, **kw)), \
         patch.object(runner, "_post", side_effect=lambda p, b: {"opening_gap": "x"}
                      if p == "/v1/analytics/market" and "prev_close" in b else b) as post, \
         patch("alt_agi.pipeline.deterministic._now_utc", return_value=now):
        runner.run_market_regime()
    analytics = [c[0][1] for c in post.call_args_list if c[0][0] == "/v1/analytics/market"][0]
    rec = [c[0][1] for c in post.call_args_list if c[0][0] == "/v1/intelligence"][0]
    return captured, analytics, rec


_OPEN = datetime(2026, 12, 16, 14, 36, tzinfo=timezone.utc)   # 09:36 ET


def test_open_refresh_gap_uses_previous_session_close():
    captured, analytics, rec = _run_regime(_OPEN)
    assert captured["/v1/market-data/regime-inputs"]["before"] == _SESSION
    assert captured["/v1/market-data/daily"]["before"] == _SESSION
    assert analytics["prev_close"] == "600" and analytics["or_open"] == "603"
    assert any(lim.startswith("TIMING: open refresh") for lim in rec["limitations"])


def test_open_refresh_refuses_a_same_day_close_as_previous_close():
    _, analytics, rec = _run_regime(_OPEN, latest_date=_SESSION, latest_close="597")
    assert "prev_close" not in analytics
    assert any(lim.startswith("OPENING_GAP_UNAVAILABLE") for lim in rec["limitations"])


# ── D3: wording ───────────────────────────────────────────────────────────────

def test_regime_limitations_are_advisory_consistent():
    _, _, rec = _run_regime(_OPEN)
    text = " ".join(rec["limitations"])
    assert "may supersede" not in text and "pre-session estimate" not in text
    assert "never supersede" in text


@pytest.mark.parametrize("now,prefix", [
    (datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc), "TIMING: pre-open"),       # 08:00 ET
    (datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc), "TIMING: open refresh"),   # 10:00 ET
    (datetime(2026, 12, 16, 21, 30, tzinfo=timezone.utc), "TIMING: post-close"),    # 16:30 ET
    (datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc), "TIMING: post-close"),     # later day
    (datetime(2026, 12, 15, 23, 0, tzinfo=timezone.utc), "TIMING: computed before"),
])
def test_regime_timing_note(now, prefix):
    assert _regime_timing_note(now, _SESSION, gap_used=False).startswith(prefix)


# ── D2: filing window in trading days ─────────────────────────────────────────

@pytest.mark.parametrize("filed,sessions", [
    (_SESSION, 0),
    ("2026-12-15", 1),
    ("2026-12-09", 5),      # Wed → Wed: 7 calendar days, 5 trading days
    ("2026-12-08", 6),
    ("2026-12-17", -1),     # look-ahead
])
def test_filing_age_sessions(filed, sessions):
    assert _filing_age_sessions({"filed_at": filed}, _SESSION) == sessions


def test_weekend_and_holiday_filings_count_trading_days():
    # Monday session: Friday filing = 1 session back, Saturday filing = 0
    assert _filing_age_sessions({"filed_at": "2026-12-11"}, "2026-12-14") == 1
    assert _filing_age_sessions({"filed_at": "2026-12-12"}, "2026-12-14") == 0
    # 2026-12-25 is a holiday: filed 12-23 (Wed) for the 12-28 (Mon) session
    assert _filing_age_sessions({"filed_at": "2026-12-23"}, "2026-12-28") == 2
    assert _filing_age_sessions({}, _SESSION) is None


def _research(news, filings):
    runner = _runner()

    def fake_get(path, params=None):
        if path == "/v1/intelligence":
            return {"items": []}
        if path == "/v1/market-data/sec-filings":
            return filings
        raise AssertionError(path)
    with patch.object(runner, "_get", side_effect=fake_get), \
         patch.object(runner, "_post", side_effect=lambda p, b: b) as post, \
         patch("alt_agi.adapters.marketaux.MarketauxAdapter.news_for_symbols_sync", return_value=news):
        runner.run_catalyst_research(["NVDA"])
    rec = post.call_args[0][1]
    return rec["typed_output"]["catalysts"][0], rec


def test_8k_five_trading_days_back_is_in_the_window():
    filings = {"available": True, "data_errors": [], "filings": [
        {"form": "8-K", "filed_at": "2026-12-09", "items": ["8.01"], "accession_no": "0001-26-000123"}]}
    ok_news = {"available": True, "articles": [], "limitations": []}
    cat, rec = _research(ok_news, filings)
    assert any("2026-12-09" in e["description"] for e in rec["evidence"])
    assert f"past {FILING_WINDOW_SESSIONS} trading days" in rec["summary"]


def test_none_found_without_news_leg_has_capped_confidence():
    empty = {"available": True, "filings": [], "data_errors": []}
    cat, rec = _research(mx._not_configured(), empty)
    assert cat["status"] == "NONE_FOUND"
    assert cat["catalyst_confidence"] == SINGLE_LEG_NONE_CONFIDENCE
    assert "trading days" in cat["factual_summary"]
    assert any(lim.startswith("NEWS_NOT_ASSESSED") for lim in rec["limitations"])
    ok_news = {"available": True, "articles": [], "limitations": []}
    cat, rec = _research(ok_news, empty)
    assert cat["catalyst_confidence"] == 1.0
    assert not any(lim.startswith("NEWS_NOT_ASSESSED") for lim in rec["limitations"])
