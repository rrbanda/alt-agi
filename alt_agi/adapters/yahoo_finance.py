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
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

logger = logging.getLogger(__name__)

_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL = 300.0  # 5 minutes — matches Marketaux adapter

DEFAULT_SYMBOLS = ["SPY", "QQQ", "IWM", "^VIX"]

# yfinance ticker aliases: map canonical names to yfinance-required symbols
_TICKER_MAP = {"VIX": "^VIX", "^VIX": "^VIX"}


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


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


def _fetch_bars_sync(symbol: str, days: int) -> dict[str, Any]:
    """Synchronous yfinance fetch — called in a thread executor to avoid blocking the event loop."""
    try:
        import yfinance as yf  # noqa: PLC0415
    except ImportError:
        return {
            "available": False,
            "symbol": symbol,
            "limitations": ["YFINANCE_NOT_INSTALLED: add yfinance>=0.2.40 to dependencies"],
            "retrieved_at": _now_utc(),
        }

    # Map canonical symbol names to yfinance-required format (e.g. VIX → ^VIX)
    yf_symbol = _TICKER_MAP.get(symbol, symbol)
    try:
        ticker = yf.Ticker(yf_symbol)
        # Request extra calendar days: weekends and holidays reduce trading days
        df = ticker.history(period=f"{days + 15}d", auto_adjust=True, actions=False)
        if df is None or df.empty:
            return {
                "available": False,
                "symbol": symbol,
                "limitations": [f"NO_DATA: yfinance returned empty dataframe for {symbol}"],
                "retrieved_at": _now_utc(),
            }

        # Sort ascending, take the last `days` trading sessions
        df = df.sort_index().tail(days)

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
            sma50 = _sma(closes, 50)
            sma200 = _sma(closes, 200)
            result["sma_50"] = str(sma50) if sma50 is not None else None
            result["sma_200"] = str(sma200) if sma200 is not None else None
            result["above_sma_50"] = bool(closes[-1] > sma50) if sma50 is not None else None
            result["above_sma_200"] = bool(closes[-1] > sma200) if sma200 is not None else None

        return result

    except Exception as exc:
        logger.debug("yfinance fetch failed symbol=%s: %s", symbol, exc)
        return {
            "available": False,
            "symbol": symbol,
            "limitations": [f"YAHOO_FINANCE_ERROR: {type(exc).__name__}: {exc}"],
            "retrieved_at": _now_utc(),
        }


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
    ) -> dict[str, Any]:
        """Fetch daily OHLCV bars and derived metrics for given symbols.

        Args:
            symbols: Ticker symbols. Defaults to ["SPY", "QQQ", "IWM", "VIX"].
            days: Number of trading days to return (5–252).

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

        cache_key = f"yahoo:{','.join(sorted(symbols))}:{days}"
        now = time.monotonic()
        if cache_key in _CACHE:
            ts, cached = _CACHE[cache_key]
            if now - ts < _CACHE_TTL:
                return {**cached, "cache_age_seconds": int(now - ts)}

        loop = asyncio.get_event_loop()
        tasks = [
            loop.run_in_executor(None, _fetch_bars_sync, symbol, days)
            for symbol in symbols
        ]
        raw_results = await asyncio.gather(*tasks, return_exceptions=True)

        symbol_data: dict[str, Any] = {}
        all_limitations: list[str] = []

        for symbol, result in zip(symbols, raw_results):
            if isinstance(result, Exception):
                symbol_data[symbol] = {
                    "available": False,
                    "symbol": symbol,
                    "limitations": [f"GATHER_ERROR: {result}"],
                }
                all_limitations.append(f"{symbol}: GATHER_ERROR: {result}")
            else:
                symbol_data[symbol] = result
                if not result.get("available"):
                    all_limitations.extend(result.get("limitations", []))

        output: dict[str, Any] = {
            "symbols": symbol_data,
            "source_type": "PUBLIC_OBSERVATION",
            "retrieved_at": _now_utc(),
            "limitations": all_limitations,
        }
        _CACHE[cache_key] = (now, output)
        return {**output, "cache_age_seconds": 0}

    async def spy_regime_inputs(self, *, days: int = 10) -> dict[str, Any]:
        """SPY + QQQ + VIX returns pre-formatted for direct use by the market-regime skill.

        Returns spy_returns, qqq_returns, spy_realized_vol_annualized, spy_sma_50,
        spy_sma_200, spy_above_sma_50, spy_above_sma_200, vix_latest_close — ready
        to pass directly to POST /v1/analytics/market.

        This is the primary use case: market-regime skill calls this endpoint to obtain
        SPY data without waiting for the ORB worker to submit a MARKET snapshot.
        source_type=PUBLIC_OBSERVATION — confirmed daily closes, not intraday quotes.
        """
        data = await self.daily_bars(symbols=["SPY", "QQQ", "^VIX"], days=days)
        spy = data["symbols"].get("SPY", {})
        qqq = data["symbols"].get("QQQ", {})
        vix = data["symbols"].get("^VIX", {})

        result: dict[str, Any] = {
            "source_type": "PUBLIC_OBSERVATION",
            "retrieved_at": data["retrieved_at"],
            "limitations": list(data["limitations"]),
            "cache_age_seconds": data.get("cache_age_seconds", 0),
        }

        if spy.get("available"):
            result.update({
                "spy_returns": spy.get("returns", []),
                "spy_realized_vol_annualized": spy.get("realized_vol_annualized"),
                "spy_latest_close": spy.get("latest_close"),
                "spy_latest_date": spy.get("latest_date"),
                "spy_sma_50": spy.get("sma_50"),
                "spy_sma_200": spy.get("sma_200"),
                "spy_above_sma_50": spy.get("above_sma_50"),
                "spy_above_sma_200": spy.get("above_sma_200"),
                "spy_available": True,
            })
        else:
            result["spy_available"] = False
            result["limitations"].extend(spy.get("limitations", ["SPY data unavailable"]))

        if qqq.get("available"):
            result.update({
                "qqq_returns": qqq.get("returns", []),
                "qqq_realized_vol_annualized": qqq.get("realized_vol_annualized"),
                "qqq_available": True,
            })
        else:
            result["qqq_available"] = False

        if vix.get("available"):
            result.update({
                "vix_latest_close": vix.get("latest_close"),
                "vix_available": True,
            })
        else:
            result["vix_available"] = False

        return result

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
            "SPY": "S&P 500", "QQQ": "Nasdaq 100", "IWM": "Small Caps", "DIA": "Dow Jones",
            "XLK": "Technology", "XLF": "Financials", "XLE": "Energy", "XLV": "Healthcare",
            "XLI": "Industrials", "XLY": "Discretionary", "XLP": "Staples", "XLU": "Utilities",
            "XLRE": "Real Estate", "XLB": "Materials", "XLC": "Communications",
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
                "ema50": sym_data.get("sma_50"),    # SMA50 proxy for EMA50
                "ema200": sym_data.get("sma_200"),  # SMA200 proxy for EMA200
                "above_ema50": sym_data.get("above_sma_50"),
                "above_ema200": sym_data.get("above_sma_200"),
            }

        return {
            "sectors": result,
            "source_type": "PUBLIC_OBSERVATION",
            "retrieved_at": _now_utc(),
            "limitations": limitations,
            "cache_age_seconds": data.get("cache_age_seconds", 0),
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
        df = ticker.history(period="2d", interval="1m", prepost=True, auto_adjust=True, actions=False)
        if df is None or df.empty:
            return {"available": False, "symbol": symbol, "limitations": ["NO_DATA"]}

        df.index = df.index.tz_convert(ET)

        session_dt = _date.fromisoformat(session_date)
        # Walk back up to 4 calendar days to find a date with AH data (handles weekends/holidays)
        ah_df = None
        prior_date = None
        for days_back in range(1, 5):
            candidate = session_dt - _td(days=days_back)
            mask = (
                (df.index.date == candidate)
                & (df.index.time >= _time(16, 0))
                & (df.index.time < _time(20, 0))
            )
            if mask.any():
                ah_df = df[mask]
                prior_date = candidate
                break

        if ah_df is None or ah_df.empty:
            return {"available": False, "symbol": symbol, "limitations": ["NO_AH_DATA_PRIOR_SESSION"]}

        reg_close_mask = (
            (df.index.date == prior_date)
            & (df.index.time >= _time(15, 55))
            & (df.index.time <= _time(16, 1))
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
            _fut = _p.submit(ticker.history, period="2d", interval="1m", prepost=True,
                             auto_adjust=True, actions=False)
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
            (df.index.date == prior_date)
            & (df.index.time >= _time(15, 55))
            & (df.index.time <= _time(16, 1))
        ]
        premarket_df = df[
            (df.index.date == today)
            & (df.index.time < _time(9, 30))
        ]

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
