"""Tests for catalyst type classification and Marketaux sync integration."""
from datetime import datetime, timezone
import time

import pytest

from alt_agi.pipeline.deterministic import _classify_catalyst_type, CATALYST_BOOST_BY_TYPE

_SESSION_DT = datetime(2024, 1, 2, tzinfo=timezone.utc)


def _recent_8k():
    return [{"form": "8-K", "filed_at": "2024-01-02"}]


def _old_filing():
    return [{"form": "8-K", "filed_at": "2023-12-01"}]


# ── _classify_catalyst_type() ────────────────────────────────────────────────

def _ctype(filings, articles, session_dt=_SESSION_DT, **kw):
    """Unpack just the catalyst type (first element of the (type, confidence) tuple)."""
    return _classify_catalyst_type(filings, articles, session_dt, **kw)[0]


def test_no_data_returns_none():
    assert _ctype([], []) == "NONE"


def test_no_data_confidence_is_one():
    _, confidence = _classify_catalyst_type([], [], _SESSION_DT)
    assert confidence == 1.0


def test_recent_filing_no_news_filing_only():
    assert _ctype(_recent_8k(), []) == "FILING_ONLY"


def test_old_filing_no_news_none():
    assert _ctype(_old_filing(), []) == "NONE"


def test_analyst_upgrade_news():
    articles = [{"title": "AAPL Analyst Upgrade to Outperform", "description": "price target raised",
                 "symbols": ["AAPL"], "published_at": "2024-01-02T09:00:00Z"}]
    assert _ctype([], articles) == "ANALYST_ACTION"


def test_analyst_downgrade_news():
    articles = [{"title": "TSLA Downgrade to Underperform", "description": "analyst cuts rating",
                 "symbols": ["TSLA"], "published_at": "2024-01-02T09:00:00Z"}]
    # A downgrade is bearish for a long-only gap-up entry — never a positive catalyst
    assert _ctype([], articles) == "BEARISH_NEWS"


def test_fda_approval_news():
    articles = [{"title": "FDA Approves MRNA Drug", "description": "regulatory clearance granted",
                 "symbols": ["MRNA"], "published_at": "2024-01-02T09:00:00Z"}]
    assert _ctype([], articles) == "REGULATORY_EVENT"


def test_merger_news_regulatory():
    articles = [{"title": "Company Acquisition Announced", "description": "merger clearance received",
                 "symbols": ["XYZ"], "published_at": "2024-01-02T09:00:00Z"}]
    assert _ctype([], articles) == "REGULATORY_EVENT"


def test_earnings_filing_plus_news():
    articles = [{"title": "TSLA Beats Earnings Expectations", "description": "EPS beat quarterly results",
                 "symbols": ["TSLA"], "published_at": "2024-01-02T09:00:00Z"}]
    # Recent 8-K + earnings news → EARNINGS_SURPRISE
    assert _ctype(_recent_8k(), articles) == "EARNINGS_SURPRISE"


def test_earnings_news_only_no_filing():
    articles = [{"title": "Company Reports Strong Revenue", "description": "quarterly profit beat",
                 "symbols": ["ABC"], "published_at": "2024-01-02T09:00:00Z"}]
    # News has earnings keywords but no SEC filing → NEWS_ONLY
    assert _ctype([], articles) == "NEWS_ONLY"


def test_sector_macro_news():
    articles = [{"title": "Fed Rate Decision Today", "description": "inflation data macro economy",
                 "symbols": [], "published_at": "2024-01-02T09:00:00Z"}]
    assert _ctype([], articles) == "SECTOR_CATALYST"


def test_etf_news_sector():
    articles = [{"title": "Semiconductor ETF Surges", "description": "index sector rotation",
                 "symbols": ["SMH"], "published_at": "2024-01-02T09:00:00Z"}]
    assert _ctype([], articles) == "SECTOR_CATALYST"


def test_unrecognised_news_returns_news_only():
    articles = [{"title": "Stock Surges on Volume", "description": "unusual activity observed",
                 "symbols": ["XYZ"], "published_at": "2024-01-02T09:00:00Z"}]
    assert _ctype([], articles) == "NEWS_ONLY"


def test_regulatory_beats_analyst_in_precedence():
    articles = [{"title": "FDA Approves Drug After Analyst Upgrade", "description": "clearance upgrade",
                 "symbols": ["MRNA"], "published_at": "2024-01-02T09:00:00Z"}]
    # Regulatory keywords take precedence over analyst keywords
    assert _ctype([], articles) == "REGULATORY_EVENT"


def test_empty_articles_list_with_old_filing():
    # Old filing (> 2 days) and no articles → NONE
    assert _ctype(_old_filing(), []) == "NONE"


# ── CATALYST_BOOST_BY_TYPE ──────────────────────────────────────────────────

def test_catalyst_boost_earnings_highest():
    assert CATALYST_BOOST_BY_TYPE["EARNINGS_SURPRISE"] > CATALYST_BOOST_BY_TYPE["ANALYST_ACTION"]
    assert CATALYST_BOOST_BY_TYPE["ANALYST_ACTION"] > CATALYST_BOOST_BY_TYPE["NEWS_ONLY"]
    assert CATALYST_BOOST_BY_TYPE["NEWS_ONLY"] > CATALYST_BOOST_BY_TYPE["SECTOR_CATALYST"]
    assert CATALYST_BOOST_BY_TYPE["NONE"] == 0.0


def test_catalyst_boost_regulatory_high():
    assert CATALYST_BOOST_BY_TYPE["REGULATORY_EVENT"] >= CATALYST_BOOST_BY_TYPE["ANALYST_ACTION"]


def test_all_types_present():
    for t in ("EARNINGS_SURPRISE", "REGULATORY_EVENT", "ANALYST_ACTION",
              "NEWS_ONLY", "FILING_ONLY", "SECTOR_CATALYST", "NONE"):
        assert t in CATALYST_BOOST_BY_TYPE, f"Missing type: {t}"


def test_boost_signs_match_catalyst_direction():
    from alt_agi.pipeline.deterministic import NEGATIVE_CATALYST_TYPES
    for t, b in CATALYST_BOOST_BY_TYPE.items():
        if t in NEGATIVE_CATALYST_TYPES:
            assert b < 0.0, f"{t} must be a penalty, got {b}"
        else:
            assert b >= 0.0, f"{t} has negative boost {b}"


# ── Marketaux sync adapter ────────────────────────────────────────────────────

def test_marketaux_sync_no_token_returns_unavailable():
    from alt_agi.adapters.marketaux import MarketauxAdapter
    adapter = MarketauxAdapter(api_token="")
    result = adapter.news_for_symbols_sync(["AAPL"])
    assert result["available"] is False
    assert result["articles"] == []
    assert any("not configured" in lim for lim in result["limitations"])


def test_marketaux_sync_uses_cache():
    from alt_agi.adapters.marketaux import MarketauxAdapter, _CACHE

    cache_key = "news:AAPL"
    _CACHE[cache_key] = (time.monotonic(), {
        "available": True, "stale": False,
        "articles": [{"title": "cached article"}], "limitations": []
    })
    adapter = MarketauxAdapter(api_token="test-token")
    result = adapter.news_for_symbols_sync(["AAPL"])
    assert result["articles"][0]["title"] == "cached article"
    _CACHE.pop(cache_key, None)


def test_marketaux_sync_returns_unavailable_shape():
    from alt_agi.adapters.marketaux import MarketauxAdapter
    adapter = MarketauxAdapter(api_token="")
    result = adapter.news_for_symbols_sync(["TSLA"])
    assert "available" in result
    assert "articles" in result
    assert "limitations" in result
    assert isinstance(result["articles"], list)
    assert isinstance(result["limitations"], list)
