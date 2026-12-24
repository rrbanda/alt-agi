"""Yahoo Finance adapter — public market data via yfinance.

Fetches daily OHLCV bars and derived metrics for market regime assessment.
Data is source_type=PUBLIC_OBSERVATION — no account scope, shareable across
all operational environments (paper, live, test).

Primary use: breaks the market-regime skill's dependency on the ORB worker
having already submitted a MARKET snapshot. Hermes can compute SPY regime
independently from public data on demand.

Rate: yfinance is free and unauthenticated. Results cached 5 minutes.
"""

from __future__ import annotations

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, UTC
from decimal import Decimal
from typing import Any, cast
from zoneinfo import ZoneInfo

from alt_agi.contracts.core import SourceType
from alt_agi.adapters.data_errors import (
    cache_get,
    cache_put,
    data_error,
    error_from_exception,
    with_errors,
)
import contextlib

logger = logging.getLogger(__name__)

_CACHE: dict[str, tuple[float, Any]] = {}
_ET = ZoneInfo("America/New_York")
_SMA_LOOKBACK_SESSIONS = 210  # enough sessions for SMA200 with a small buffer
_CACHE_TTL = 300.0  # 5 minutes — matches Marketaux adapter
_CACHE_TTL_EARNINGS = 3600.0  # 1 hour for per-symbol earnings data

DEFAULT_SYMBOLS = ["SPY", "QQQ", "IWM", "^VIX"]

# yfinance ticker aliases: map canonical names to yfinance-required symbols
_TICKER_MAP = {"VIX": "^VIX", "^VIX": "^VIX"}
_PROVIDER = "yahoo-finance"


def _yf_timeout() -> float:
    """Per-request yfinance HTTP timeout (seconds) — ALT_AGI_YAHOO_TIMEOUT_SECONDS."""
    from alt_agi.config import settings  # noqa: PLC0415

    return float(settings.YAHOO_TIMEOUT_SECONDS)


def _now_utc() -> str:
    return datetime.now(UTC).isoformat()


def _d(x) -> Decimal:
    return Decimal(str(x))


def _annualized_vol(returns: list[Decimal], periods_per_year: int = 252) -> Decimal | None:
    """Realized annualized volatility from a series of period returns."""
    n = len(returns)
    if n < 2:
        return None
    nd = _d(n)
    mean = sum(returns) / nd
    variance = sum((r - mean) ** 2 for r in returns) / (_d(n - 1))
    return (variance * _d(periods_per_year)).sqrt()


def _sma(prices: list[Decimal], window: int) -> Decimal | None:
    """Simple moving average of the last `window` prices."""
    if len(prices) < window:
        return None
    subset = prices[-window:]
    return sum(subset) / _d(window)


# Rows without prices are skipped and a missing volume counts as 0: yfinance can return a row
# with no prices (e.g. a session not settled yet), and a Decimal('NaN') close raised
# InvalidOperation on the first comparison, emptying the whole symbol (#155).
def _fetch_bars_sync(symbol: str, days: int, before: date | None = None) -> dict[str, Any]:
    """Synchronous yfinance fetch — called in a thread executor to avoid blocking the event loop.

    ``before`` (an ET session date) keeps only bars dated strictly before it, so every
    derived value (returns, realized vol, SMAs, ``latest_close``) is a *prior-session*
    feature for that session — independent of the wall clock. Without it, today's
    in-progress bar is dropped only while the regular session is open.
    """
    try:
        import yfinance as yf  # noqa: PLC0415
    except ImportError:
        return with_errors(
            {
                "available": False,
                "symbol": symbol,
                "limitations": ["YFINANCE_NOT_INSTALLED: add yfinance>=0.2.40 to dependencies"],
                "retrieved_at": _now_utc(),
            },
            [
                data_error(
                    _PROVIDER,
                    "unavailable",
                    "yfinance is not installed",
                    retryable=False,
                    absence="price bars",
                    symbol=symbol,
                    reason="not_installed",
                )
            ],
        )

    # Map canonical symbol names to yfinance-required format (e.g. VIX → ^VIX)
    yf_symbol = _TICKER_MAP.get(symbol, symbol)
    try:
        ticker = yf.Ticker(yf_symbol)
        # SMAs need >= 200 sessions regardless of how many bars the caller wants
        # returned, so always fetch at least ~210 sessions (calendar days ≈
        # sessions * 7/5 plus a holiday buffer).
        fetch_sessions = max(days, _SMA_LOOKBACK_SESSIONS)
        df = ticker.history(
            period=f"{fetch_sessions * 7 // 5 + 20}d",
            auto_adjust=True,
            actions=False,
            timeout=_yf_timeout(),
        )
        if df is None or df.empty:
            return with_errors(
                {
                    "available": False,
                    "symbol": symbol,
                    "limitations": [f"NO_DATA: yfinance returned empty dataframe for {symbol}"],
                    "retrieved_at": _now_utc(),
                },
                [
                    data_error(
                        _PROVIDER, "unavailable", f"empty response for {symbol}", absence="price bars", symbol=symbol
                    )
                ],
            )

        df = df.sort_index().dropna(subset=["Open", "High", "Low", "Close"]).fillna({"Volume": 0})
        if before is not None:
            # Prior-session features for `before`: drop that session's own (partial or
            # final) bar and anything later.
            df = df[[d.date() < before for d in df.index]]
        else:
            # Drop today's in-progress daily bar: during the session yfinance returns
            # a partial row for today, which is not a confirmed close.
            now_et = datetime.now(_ET)
            if len(df) and df.index[-1].date() == now_et.date() and now_et.hour < 16:
                df = df.iloc[:-1]
        if df.empty:
            return {
                "available": False,
                "symbol": symbol,
                "limitations": [f"NO_DATA: no confirmed daily closes for {symbol}"],
                "retrieved_at": _now_utc(),
            }

        # SMAs from the full history; everything else from the last `days` sessions
        all_closes = [_d(str(round(float(c), 6))) for c in df["Close"].tolist()]
        sma50 = _sma(all_closes, 50)
        sma200 = _sma(all_closes, 200)
        df = df.tail(days)

        closes = [_d(str(round(float(c), 6))) for c in df["Close"].tolist()]
        opens = [_d(str(round(float(o), 6))) for o in df["Open"].tolist()]
        highs = [_d(str(round(float(h), 6))) for h in df["High"].tolist()]
        lows = [_d(str(round(float(lo), 6))) for lo in df["Low"].tolist()]
        volumes = [int(v) for v in df["Volume"].tolist()]
        dates = [str(d.date()) for d in df.index.tolist()]

        # Simple daily returns from adjusted closes
        returns: list[Decimal] = []
        for i in range(1, len(closes)):
            if closes[i - 1] > 0:
                returns.append((closes[i] - closes[i - 1]) / closes[i - 1])

        result: dict[str, Any] = {
            "available": True,
            "symbol": symbol,
            "bar_count": len(closes),
            "dates": dates,
            "closes": [str(c) for c in closes],
            "opens": [str(o) for o in opens],
            "highs": [str(h) for h in highs],
            "lows": [str(lo) for lo in lows],
            "volumes": volumes,
            "returns": [str(r) for r in returns],
            "limitations": [],
            "retrieved_at": _now_utc(),
            "source": "YAHOO_FINANCE",
        }

        if len(returns) >= 2:
            vol = _annualized_vol(returns)
            result["realized_vol_annualized"] = str(vol) if vol is not None else None

        if closes:
            result["latest_close"] = str(closes[-1])
            result["latest_date"] = dates[-1] if dates else None
            result["sma_50"] = str(sma50) if sma50 is not None else None
            result["sma_200"] = str(sma200) if sma200 is not None else None
            result["above_sma_50"] = bool(closes[-1] > sma50) if sma50 is not None else None
            result["above_sma_200"] = bool(closes[-1] > sma200) if sma200 is not None else None

        return result

    except Exception as exc:
        logger.debug("yfinance fetch failed symbol=%s: %s", symbol, exc)
        return with_errors(
            {
                "available": False,
                "symbol": symbol,
                "limitations": [f"YAHOO_FINANCE_ERROR: {type(exc).__name__}: {exc}"],
                "retrieved_at": _now_utc(),
            },
            [error_from_exception(_PROVIDER, exc, absence="price bars", symbol=symbol)],
        )


def _fetch_intraday_sync(symbol: str, interval: str, days: int) -> dict[str, Any]:
    """Synchronous intraday bars fetch — called in thread executor."""
    try:
        import yfinance as yf  # noqa: PLC0415
    except ImportError:
        return with_errors(
            {
                "available": False,
                "symbol": symbol,
                "interval": interval,
                "bars": [],
                "limitations": ["YFINANCE_NOT_INSTALLED"],
                "source_type": SourceType.PUBLIC_OBSERVATION.value,
                "retrieved_at": _now_utc(),
            },
            [
                data_error(
                    _PROVIDER,
                    "unavailable",
                    "yfinance is not installed",
                    retryable=False,
                    absence="intraday bars",
                    symbol=symbol,
                    reason="not_installed",
                )
            ],
        )
    yf_symbol = _TICKER_MAP.get(symbol, symbol)
    try:
        period_map = {1: "1d", 2: "2d", 3: "5d", 4: "5d", 5: "5d"}
        period = period_map.get(days, "5d")
        ticker = yf.Ticker(yf_symbol)
        df = ticker.history(period=period, interval=interval, auto_adjust=True, actions=False, timeout=_yf_timeout())
        if df is None or df.empty:
            return with_errors(
                {
                    "available": False,
                    "symbol": symbol,
                    "interval": interval,
                    "bars": [],
                    "limitations": [f"NO_DATA: yfinance returned no intraday data for {symbol}"],
                    "source_type": SourceType.PUBLIC_OBSERVATION.value,
                    "retrieved_at": _now_utc(),
                },
                [
                    data_error(
                        _PROVIDER,
                        "unavailable",
                        f"empty intraday response for {symbol}",
                        absence="intraday bars",
                        symbol=symbol,
                    )
                ],
            )

        bars = []
        for ts, row in df.iterrows():
            bars.append(
                {
                    "t": ts.isoformat(),
                    "o": str(round(float(row["Open"]), 6)),
                    "h": str(round(float(row["High"]), 6)),
                    "l": str(round(float(row["Low"]), 6)),
                    "c": str(round(float(row["Close"]), 6)),
                    "v": int(row["Volume"]),
                }
            )

        return {
            "available": True,
            "symbol": symbol,
            "interval": interval,
            "bar_count": len(bars),
            "bars": bars,
            "limitations": [],
            "source_type": SourceType.PUBLIC_OBSERVATION.value,
            "retrieved_at": _now_utc(),
        }
    except Exception as exc:
        logger.debug("intraday fetch failed symbol=%s interval=%s: %s", symbol, interval, exc)
        return with_errors(
            {
                "available": False,
                "symbol": symbol,
                "interval": interval,
                "bars": [],
                "limitations": [f"YAHOO_FINANCE_ERROR: {type(exc).__name__}: {str(exc)[:120]}"],
                "source_type": SourceType.PUBLIC_OBSERVATION.value,
                "retrieved_at": _now_utc(),
            },
            [error_from_exception(_PROVIDER, exc, absence="intraday bars", symbol=symbol)],
        )


def _fetch_earnings_sync(symbol: str) -> dict[str, Any]:
    """Synchronous earnings calendar fetch via yfinance Ticker.calendar."""
    try:
        import yfinance as yf  # noqa: PLC0415
        import pandas as pd  # noqa: PLC0415
    except ImportError:
        return with_errors(
            {
                "available": False,
                "symbol": symbol,
                "limitations": ["YFINANCE_NOT_INSTALLED"],
                "source_type": SourceType.PUBLIC_OBSERVATION.value,
                "retrieved_at": _now_utc(),
            },
            [
                data_error(
                    _PROVIDER,
                    "unavailable",
                    "yfinance is not installed",
                    retryable=False,
                    absence="scheduled earnings",
                    symbol=symbol,
                    reason="not_installed",
                )
            ],
        )
    try:
        ticker = yf.Ticker(symbol)
        cal = ticker.calendar  # dict or DataFrame depending on yfinance version
        if cal is None or (hasattr(cal, "empty") and cal.empty):
            return with_errors(
                {
                    "available": False,
                    "symbol": symbol,
                    "limitations": ["NO_EARNINGS_DATA: yfinance returned no calendar data"],
                    "source_type": SourceType.PUBLIC_OBSERVATION.value,
                    "retrieved_at": _now_utc(),
                },
                [
                    data_error(
                        _PROVIDER,
                        "unavailable",
                        f"no calendar data returned for {symbol}",
                        absence="scheduled earnings",
                        symbol=symbol,
                    )
                ],
            )

        # yfinance ≥0.2.x returns a dict; older versions returned a DataFrame
        if isinstance(cal, dict):
            cal_dict = cal
        else:
            # DataFrame: transpose and convert first column to dict
            try:
                cal_dict = cal.iloc[:, 0].to_dict()
            except Exception:
                cal_dict = {}

        # Extract earnings date(s) — may be a list, Timestamp, or None
        raw_date = cal_dict.get("Earnings Date")
        earnings_date: str | None = None
        if raw_date is not None:
            if isinstance(raw_date, (list, tuple)) and len(raw_date) > 0:
                with contextlib.suppress(Exception):
                    earnings_date = str(pd.Timestamp(raw_date[0]).date())
            else:
                with contextlib.suppress(Exception):
                    earnings_date = str(pd.Timestamp(raw_date).date())

        def _decimal_str(val) -> str | None:
            if val is None:
                return None
            try:
                return str(round(float(val), 4))
            except (TypeError, ValueError):
                return None

        return {
            "available": True,
            "symbol": symbol,
            "earnings_date": earnings_date,
            "earnings_time": "unknown",  # yfinance doesn't expose amc/bmo reliably
            "eps_estimate": _decimal_str(cal_dict.get("Earnings Average")),
            "eps_low": _decimal_str(cal_dict.get("Earnings Low")),
            "eps_high": _decimal_str(cal_dict.get("Earnings High")),
            "revenue_estimate": _decimal_str(cal_dict.get("Revenue Average")),
            "revenue_low": _decimal_str(cal_dict.get("Revenue Low")),
            "revenue_high": _decimal_str(cal_dict.get("Revenue High")),
            "limitations": [],
            "source_type": SourceType.PUBLIC_OBSERVATION.value,
            "retrieved_at": _now_utc(),
        }
    except Exception as exc:
        logger.debug("earnings calendar fetch failed symbol=%s: %s", symbol, exc)
        return with_errors(
            {
                "available": False,
                "symbol": symbol,
                "limitations": [f"EARNINGS_FETCH_ERROR: {type(exc).__name__}: {str(exc)[:120]}"],
                "source_type": SourceType.PUBLIC_OBSERVATION.value,
                "retrieved_at": _now_utc(),
            },
            [error_from_exception(_PROVIDER, exc, absence="scheduled earnings", symbol=symbol)],
        )


def _bars_key(symbol: str, days: int, before: date | None) -> str:
    return f"yahoo_bars:{symbol}:{days}" + (f":<{before.isoformat()}" if before else "")


class YahooFinanceAdapter:
    """Public market data via yfinance — no auth required.

    source_type=PUBLIC_OBSERVATION: data is shareable across all environments.
    yfinance calls run in a thread executor so they never block the FastAPI event loop.
    Results cached 5 minutes to avoid upstream rate pressure.
    """

    async def daily_bars(
        self,
        symbols: list[str] | None = None,
        *,
        days: int = 10,
        before: date | None = None,
    ) -> dict[str, Any]:
        """Fetch daily OHLCV bars and derived metrics for given symbols.

        Args:
            symbols: Ticker symbols. Defaults to ["SPY", "QQQ", "IWM", "VIX"].
            days: Number of trading days to return (5–252).
            before: Only bars dated strictly before this ET session date (prior-session
                features for that session). None = latest confirmed closes.

        Returns dict keyed by:
            symbols: {SYMBOL: {available, bar_count, dates, closes, opens, highs, lows,
                                volumes, returns, realized_vol_annualized, latest_close,
                                latest_date, sma_50, sma_200, above_sma_50, above_sma_200}}
            source_type: "PUBLIC_OBSERVATION"
            retrieved_at: ISO 8601 UTC timestamp
            limitations: list of failure notes from any symbol that failed
        """
        if symbols is None:
            symbols = list(DEFAULT_SYMBOLS)
        days = max(5, min(days, 252))

        # Cached per symbol (successes 5 min; typed failures for their backoff window),
        # so one persistently failing symbol never stops the others being cached and a
        # failing symbol is attempted at most once per backoff window.
        now = time.monotonic()
        symbol_data: dict[str, Any] = {}
        ages: list[int] = []
        missing: list[str] = []
        for symbol in symbols:
            cached = cache_get(_CACHE, _bars_key(symbol, days, before), now, _CACHE_TTL)
            if cached is None:
                missing.append(symbol)
            else:
                ages.append(cached.pop("cache_age_seconds", 0))
                symbol_data[symbol] = cached

        if missing:
            loop = asyncio.get_event_loop()
            extra = (before,) if before is not None else ()
            tasks = [loop.run_in_executor(None, _fetch_bars_sync, symbol, days, *extra) for symbol in missing]
            raw_results = await asyncio.gather(*tasks, return_exceptions=True)
            for symbol, result in zip(missing, raw_results, strict=False):
                if isinstance(result, Exception):
                    result = with_errors(
                        {
                            "available": False,
                            "symbol": symbol,
                            "limitations": [f"{symbol}: GATHER_ERROR: {result}"],
                        },
                        [error_from_exception(_PROVIDER, result, absence="price bars", symbol=symbol)],
                    )
                result = cast("dict[str, Any]", result)  # an Exception was converted above
                cache_put(_CACHE, _bars_key(symbol, days, before), now, result, _CACHE_TTL)
                symbol_data[symbol] = result
                ages.append(0)

        all_limitations: list[str] = []
        for symbol in symbols:
            sd = symbol_data[symbol]
            if not sd.get("available"):
                all_limitations.extend(sd.get("limitations", []))

        ordered = {symbol: symbol_data[symbol] for symbol in symbols}
        data_errors = [e for sd in ordered.values() for e in sd.get("data_errors") or []]
        output: dict[str, Any] = {
            "symbols": ordered,
            "source_type": SourceType.PUBLIC_OBSERVATION.value,
            "retrieved_at": _now_utc(),
            "limitations": all_limitations,
            "data_errors": data_errors,
            "data_status": "partial" if data_errors else "ok",
        }
        return {**output, "cache_age_seconds": max(ages, default=0)}

    async def spy_regime_inputs(self, *, days: int = 10, before: date | None = None) -> dict[str, Any]:
        """SPY + QQQ + VIX returns pre-formatted for direct use by the market-regime skill.

        Returns spy_returns, qqq_returns, spy_realized_vol_annualized, spy_sma_50,
        spy_sma_200, spy_above_sma_50, spy_above_sma_200, vix_latest_close — ready
        to pass directly to POST /v1/analytics/market.

        This is the primary use case: market-regime skill calls this endpoint to obtain
        SPY data without waiting for the ORB worker to submit a MARKET snapshot.
        source_type=PUBLIC_OBSERVATION — confirmed daily closes, not intraday quotes.
        """
        data = await self.daily_bars(symbols=["SPY", "QQQ", "^VIX"], days=days, before=before)
        spy = data["symbols"].get("SPY", {})
        qqq = data["symbols"].get("QQQ", {})
        vix = data["symbols"].get("^VIX", {})

        result: dict[str, Any] = {
            "source_type": SourceType.PUBLIC_OBSERVATION.value,
            "retrieved_at": data["retrieved_at"],
            "limitations": list(data["limitations"]),
            "cache_age_seconds": data.get("cache_age_seconds", 0),
            "data_errors": list(data.get("data_errors") or []),
        }

        if spy.get("available"):
            result.update(
                {
                    "spy_returns": spy.get("returns", []),
                    "spy_realized_vol_annualized": spy.get("realized_vol_annualized"),
                    "spy_latest_close": spy.get("latest_close"),
                    "spy_latest_date": spy.get("latest_date"),
                    "spy_sma_50": spy.get("sma_50"),
                    "spy_sma_200": spy.get("sma_200"),
                    "spy_above_sma_50": spy.get("above_sma_50"),
                    "spy_above_sma_200": spy.get("above_sma_200"),
                    "spy_available": True,
                }
            )
        else:
            result["spy_available"] = False
            result["limitations"].extend(spy.get("limitations", ["SPY data unavailable"]))

        if qqq.get("available"):
            result.update(
                {
                    "qqq_returns": qqq.get("returns", []),
                    "qqq_realized_vol_annualized": qqq.get("realized_vol_annualized"),
                    "qqq_available": True,
                }
            )
        else:
            result["qqq_available"] = False

        if vix.get("available"):
            result.update(
                {
                    "vix_latest_close": vix.get("latest_close"),
                    "vix_available": True,
                }
            )
        else:
            result["vix_available"] = False

        return result

    async def intraday_bars(
        self,
        symbol: str,
        *,
        interval: str = "5m",
        days: int = 1,
    ) -> dict[str, Any]:
        """Intraday OHLCV bars from Yahoo Finance.

        Args:
            symbol: Ticker (e.g. "SPY").
            interval: Bar size — one of "1m", "5m", "15m", "30m", "60m".
            days: Number of calendar days of history (1–5).

        Returns dict with bars list [{t, o, h, l, c, v}] and metadata.
        source_type=PUBLIC_OBSERVATION. Cached 5 minutes.
        """
        cache_key = f"intraday:{symbol}:{interval}:{days}"
        now = time.monotonic()
        cached = cache_get(_CACHE, cache_key, now, _CACHE_TTL)
        if cached is not None:
            return cached

        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, _fetch_intraday_sync, symbol, interval, days)
        cache_put(_CACHE, cache_key, now, result, _CACHE_TTL)  # failures: backoff window only
        return {**result, "cache_age_seconds": 0}

    async def earnings_calendar(self, symbol: str) -> dict[str, Any]:
        """Earnings calendar for one symbol via yfinance Ticker.calendar.

        Returns earnings_date, eps_estimate, revenue_estimate.
        source_type=PUBLIC_OBSERVATION. Cached 1 hour.
        """
        cache_key = f"earnings:{symbol}"
        now = time.monotonic()
        cached = cache_get(_CACHE, cache_key, now, _CACHE_TTL_EARNINGS)
        if cached is not None:
            return cached

        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, _fetch_earnings_sync, symbol)
        cache_put(_CACHE, cache_key, now, result, _CACHE_TTL_EARNINGS)  # failures: backoff window only
        return {**result, "cache_age_seconds": 0}

    async def sector_uptrend_data(self) -> dict[str, Any]:
        """Fetch SMA50/SMA200 for 15 sector ETFs + major indices.

        Returns data ready for alt_agi.analytics.market.sector_uptrend_participation().
        Uses SMA50/SMA200 as proxies for EMA50/EMA200 (reasonable for regime assessment).
        source_type=PUBLIC_OBSERVATION. Cached 5 minutes (via daily_bars).

        Returns:
            sectors: {symbol: {label, close, ema50, ema200, above_ema50, above_ema200}}
            source_type: "PUBLIC_OBSERVATION"
            retrieved_at: ISO timestamp
            limitations: list of any per-symbol issues
        """
        tickers = {
            "SPY": "S&P 500",
            "QQQ": "Nasdaq 100",
            "IWM": "Small Caps",
            "DIA": "Dow Jones",
            "XLK": "Technology",
            "XLF": "Financials",
            "XLE": "Energy",
            "XLV": "Healthcare",
            "XLI": "Industrials",
            "XLY": "Discretionary",
            "XLP": "Staples",
            "XLU": "Utilities",
            "XLRE": "Real Estate",
            "XLB": "Materials",
            "XLC": "Communications",
        }

        # 252 days gives reliable SMA200
        data = await self.daily_bars(symbols=list(tickers.keys()), days=252)
        result: dict[str, Any] = {}
        limitations = list(data.get("limitations", []))

        for sym, label in tickers.items():
            sym_data = data["symbols"].get(sym, {})
            if not sym_data.get("available"):
                result[sym] = {"label": label, "close": None, "ema50": None, "ema200": None}
                limitations.append(f"{sym}: data unavailable")
                continue

            closes_str = sym_data.get("closes", [])
            if len(closes_str) < 50:
                result[sym] = {"label": label, "close": None, "ema50": None, "ema200": None}
                limitations.append(f"{sym}: insufficient bars ({len(closes_str)}) for SMA50")
                continue

            result[sym] = {
                "label": label,
                "close": sym_data.get("latest_close"),
                "ema50": sym_data.get("sma_50"),  # SMA50 proxy for EMA50
                "ema200": sym_data.get("sma_200"),  # SMA200 proxy for EMA200
                "above_ema50": sym_data.get("above_sma_50"),
                "above_ema200": sym_data.get("above_sma_200"),
            }

        return {
            "sectors": result,
            "source_type": SourceType.PUBLIC_OBSERVATION.value,
            "retrieved_at": _now_utc(),
            "limitations": limitations,
            "cache_age_seconds": data.get("cache_age_seconds", 0),
            "data_errors": list(data.get("data_errors") or []),
        }


# ── Off-market sync helpers — called directly from thread executor context ─────


def _fetch_ah_data_sync(symbol: str, session_date: str) -> dict[str, Any]:
    """Fetch after-hours price data from prior session for one symbol via yfinance.

    Uses 2-day 1-minute bars with prepost=True. Finds prior-day AH window (16:00-20:00 ET).
    Returns: {available, symbol, prior_date, ah_close, ah_high, ah_low, ah_volume,
              reg_close, ah_move_pct, ah_range_pct, limitations}
    Always returns a dict — never raises.
    """
    try:
        import yfinance as yf  # noqa: PLC0415
        from datetime import date as _date, timedelta as _td, time as _time  # noqa: PLC0415
        from zoneinfo import ZoneInfo  # noqa: PLC0415

        ET = ZoneInfo("America/New_York")
        ticker = yf.Ticker(symbol)
        df = ticker.history(
            period="2d", interval="1m", prepost=True, auto_adjust=True, actions=False, timeout=_yf_timeout()
        )
        if df is None or df.empty:
            return {"available": False, "symbol": symbol, "limitations": ["NO_DATA"]}

        df.index = df.index.tz_convert(ET)

        session_dt = _date.fromisoformat(session_date)
        # Walk back up to 4 calendar days to find a date with AH data (handles weekends/holidays)
        ah_df = None
        prior_date = None
        for days_back in range(1, 5):
            candidate = session_dt - _td(days=days_back)
            mask = (df.index.date == candidate) & (df.index.time >= _time(16, 0)) & (df.index.time < _time(20, 0))
            if mask.any():
                ah_df = df[mask]
                prior_date = candidate
                break

        if ah_df is None or ah_df.empty:
            return {"available": False, "symbol": symbol, "limitations": ["NO_AH_DATA_PRIOR_SESSION"]}

        reg_close_mask = (
            (df.index.date == prior_date) & (df.index.time >= _time(15, 55)) & (df.index.time <= _time(16, 1))
        )
        reg_close_df = df[reg_close_mask]

        ah_close = round(float(ah_df["Close"].iloc[-1]), 4)
        ah_high = round(float(ah_df["High"].max()), 4)
        ah_low = round(float(ah_df["Low"].min()), 4)
        ah_volume = int(ah_df["Volume"].sum())

        reg_close = round(float(reg_close_df["Close"].iloc[-1]), 4) if not reg_close_df.empty else None

        ah_move_pct = None
        if reg_close and reg_close > 0:
            ah_move_pct = round((ah_close - reg_close) / reg_close * 100, 4)

        ah_range_pct = None
        if ah_low > 0:
            ah_range_pct = round((ah_high - ah_low) / ah_low * 100, 4)

        return {
            "available": True,
            "symbol": symbol,
            "prior_date": str(prior_date),
            "ah_close": ah_close,
            "ah_high": ah_high,
            "ah_low": ah_low,
            "ah_volume": ah_volume,
            "reg_close": reg_close,
            "ah_move_pct": ah_move_pct,
            "ah_range_pct": ah_range_pct,
            "limitations": [],
        }
    except Exception as exc:
        logger.debug("AH data fetch failed symbol=%s: %s", symbol, exc)
        return {
            "available": False,
            "symbol": symbol,
            "limitations": [f"AH_FETCH_ERROR: {type(exc).__name__}: {str(exc)[:80]}"],
        }


def fetch_ah_data_batch_sync(symbols: list[str], session_date: str) -> dict[str, dict]:
    """Batch AH data fetch for multiple symbols. Returns {symbol: ah_data_dict}.

    Uses ThreadPoolExecutor — max 8 concurrent yfinance calls.
    Never raises — missing symbols get available=False entries.
    """
    result: dict[str, dict] = {}
    if not symbols:
        return result
    from concurrent.futures import TimeoutError as _FuturesTimeout  # noqa: PLC0415

    with ThreadPoolExecutor(max_workers=min(len(symbols), 8)) as pool:
        futures = {pool.submit(_fetch_ah_data_sync, sym, session_date): sym for sym in symbols}
        try:
            for future in as_completed(futures, timeout=20):
                sym = futures[future]
                try:
                    result[sym] = future.result()
                except Exception as exc:
                    result[sym] = {"available": False, "symbol": sym, "limitations": [str(exc)[:100]]}
        except _FuturesTimeout:
            for sym in symbols:
                if sym not in result:
                    result[sym] = {"available": False, "symbol": sym, "limitations": ["AH_FETCH_TIMEOUT"]}
    return result


def _fetch_spy_premarket_gap_sync() -> dict[str, Any]:
    """Get SPY pre-market gap direction vs prior close using yfinance 1-minute bars.

    Returns: {available: bool, gap_pct: float, direction: 'up'|'down'|'flat'}
    direction 'up' when gap_pct > 0.2, 'down' when < -0.2, 'flat' otherwise.
    Never raises.
    """
    try:
        import yfinance as yf  # noqa: PLC0415
        from datetime import time as _time  # noqa: PLC0415
        from zoneinfo import ZoneInfo  # noqa: PLC0415

        ET = ZoneInfo("America/New_York")
        ticker = yf.Ticker("SPY")
        from concurrent.futures import ThreadPoolExecutor as _TP, TimeoutError as _FT  # noqa: PLC0415

        with _TP(max_workers=1) as _p:
            _fut = _p.submit(
                ticker.history,
                period="2d",
                interval="1m",
                prepost=True,
                auto_adjust=True,
                actions=False,
                timeout=_yf_timeout(),
            )
            try:
                df = _fut.result(timeout=15)
            except _FT:
                return {"available": False, "gap_pct": 0.0, "direction": "flat"}
        if df is None or df.empty:
            return {"available": False, "gap_pct": 0.0, "direction": "flat"}

        df.index = df.index.tz_convert(ET)
        all_dates = sorted(set(df.index.date))
        if len(all_dates) < 2:
            return {"available": False, "gap_pct": 0.0, "direction": "flat"}

        today = all_dates[-1]
        prior_date = all_dates[-2]

        reg_close_df = df[
            (df.index.date == prior_date) & (df.index.time >= _time(15, 55)) & (df.index.time <= _time(16, 1))
        ]
        premarket_df = df[(df.index.date == today) & (df.index.time < _time(9, 30))]

        if reg_close_df.empty or premarket_df.empty:
            return {"available": False, "gap_pct": 0.0, "direction": "flat"}

        reg_close = float(reg_close_df["Close"].iloc[-1])
        premarket_price = float(premarket_df["Close"].iloc[-1])

        if reg_close <= 0:
            return {"available": False, "gap_pct": 0.0, "direction": "flat"}

        gap_pct = round((premarket_price - reg_close) / reg_close * 100, 4)
        direction = "up" if gap_pct > 0.2 else ("down" if gap_pct < -0.2 else "flat")

        return {"available": True, "gap_pct": gap_pct, "direction": direction}
    except Exception as exc:
        logger.debug("SPY pre-market gap fetch failed: %s", exc)
        return {"available": False, "gap_pct": 0.0, "direction": "flat"}
