"""Issue #155: a NaN row from yfinance must not empty the regime inputs.

On 2026-12-23 the premarket regime was published INSUFFICIENT_DATA with
"decimal InvalidOperation" for SPY / QQQ / IWM while VIX parsed: yfinance can return
a row whose prices are NaN. Decimal('NaN') then raises InvalidOperation on the first
ordering comparison, and the whole symbol was reported unavailable.
"""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pandas as pd


def _df_with_nan_row(n_sessions: int = 260, last_date: str = "2026-12-22") -> pd.DataFrame:
    idx = pd.bdate_range(end=last_date, periods=n_sessions, tz="America/New_York")
    closes = [100.0 + i * 0.1 for i in range(n_sessions)]
    volumes = [1_000_000.0] * n_sessions
    df = pd.DataFrame({"Open": closes, "High": closes, "Low": closes, "Close": closes, "Volume": volumes}, index=idx)
    # the prior session's row arrives with no prices yet (volume present)
    df.iloc[-1, :4] = float("nan")
    return df


def _fetch(df: pd.DataFrame) -> dict:
    from alt_agi.adapters import yahoo_finance as yf_mod

    class FakeTicker:
        def __init__(self, *_):
            pass

        def history(self, period, **_):
            return df

    with patch("yfinance.Ticker", FakeTicker):
        return yf_mod._fetch_bars_sync("SPY", 10, before=date(2026, 12, 23))


def test_nan_price_row_is_skipped_not_fatal():
    r = _fetch(_df_with_nan_row())
    assert r["available"] is True, r.get("limitations")
    assert r["latest_date"] == "2026-12-21"  # the NaN 2026-12-22 row is skipped
    assert r["bar_count"] == 10
    assert "NaN" not in r["closes"] and r["realized_vol_annualized"] is not None
    assert r["sma_200"] is not None


def test_nan_volume_with_prices_keeps_the_bar():
    df = _df_with_nan_row()
    df.iloc[-1, :4] = 126.0  # prices present, volume NaN
    df.iloc[-1, 4] = float("nan")
    r = _fetch(df)
    assert r["available"] is True, r.get("limitations")
    assert r["latest_date"] == "2026-12-22"
    assert r["volumes"][-1] == 0
