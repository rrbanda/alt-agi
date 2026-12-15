"""TradingView screener adapter — gap scanner and momentum screens.

Uses the `tradingview-screener` Python package (free, no account, no API key).
Runs TradingView's scanner API synchronously in a thread executor to keep the
async event loop unblocked. Results cached 5 minutes.

Primary use: ORB candidate pre-filter at market open — stocks gapping up with
elevated relative volume are the starting universe for the ORB strategy.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)


def _safe_float(val: Any) -> float | None:
    """Convert to float, returning None for NaN, Inf, or unconvertible values.

    TradingView returns NaN for indicators not computed for a given stock
    (e.g. ATR for newly listed stocks, RSI for thin instruments). Python's
    json.dumps raises ValueError on NaN/Inf, so they must be normalised to None
    before any dict is serialised.
    """
    if val is None:
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None

_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL = 300.0


def _now_utc_str() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run_scan_sync(
    min_gap_pct: float,
    min_rvol: float,
    min_price: float,
    min_volume: int,
    limit: int,
    exchanges: list[str],
) -> dict[str, Any]:
    """Synchronous TradingView scan — called in thread executor."""
    try:
        from tradingview_screener import Query, col  # noqa: PLC0415
    except ImportError:
        return {
            "available": False,
            "results": [],
            "limitations": ["TRADINGVIEW_SCREENER_NOT_INSTALLED: pip install tradingview-screener"],
        }

    try:
        q = (
            Query()
            .select(
                "name", "close", "open", "gap", "change",
                "relative_volume_10d_calc", "volume",
                "average_volume_10d_calc", "market_cap_basic",
                "EMA20", "EMA50", "RSI", "ATR",
                "premarket_close", "premarket_change", "premarket_volume",
            )
            .where(col("exchange").isin(exchanges))
            .where(col("type") == "stock")
            .where(col("is_primary") == True)   # noqa: E712
            .where(col("close") >= min_price)
            .where(col("volume") >= min_volume)
        )

        if min_gap_pct > 0:
            q = q.where(col("gap") >= min_gap_pct)
        if min_rvol > 0:
            q = q.where(col("relative_volume_10d_calc") >= min_rvol)

        q = q.order_by("gap", ascending=False).limit(limit)

        count, raw = q.get_scanner_data()
        results = []
        for _, row in raw.iterrows():
            results.append({
                "symbol":               row.get("name"),
                "close":                _safe_float(row.get("close")),
                "open":                 _safe_float(row.get("open")),
                "gap_pct":              _safe_float(row.get("gap")),
                "change_pct":           _safe_float(row.get("change")),
                "relative_volume":      _safe_float(row.get("relative_volume_10d_calc")),
                "volume":               int(v) if (v := _safe_float(row.get("volume"))) is not None else None,
                "avg_volume_10d":       int(v) if (v := _safe_float(row.get("average_volume_10d_calc"))) is not None else None,
                "market_cap":           _safe_float(row.get("market_cap_basic")),
                "rsi":                  _safe_float(row.get("RSI")),
                "atr":                  _safe_float(row.get("ATR")),
                "ema20":                _safe_float(row.get("EMA20")),
                "ema50":                _safe_float(row.get("EMA50")),
                "premarket_close":      _safe_float(row.get("premarket_close")),
                "premarket_change_pct": _safe_float(row.get("premarket_change")),
                "premarket_volume":     _safe_float(row.get("premarket_volume")),
            })

        return {
            "available": True,
            "results": results,
            "total_matching": count,
            "returned": len(results),
            "limitations": [],
        }

    except Exception as exc:
        logger.debug("TradingView scan failed: %s", exc)
        return {
            "available": False,
            "results": [],
            "limitations": [f"TRADINGVIEW_SCREENER_ERROR: {type(exc).__name__}: {exc}"],
        }


class TradingViewScreenerAdapter:
    """Gap scanner and momentum screens via TradingView scanner API.

    Free, no API key required. Data is public market data (source_type=PUBLIC_OBSERVATION).
    """

    async def gap_scanner(
        self,
        *,
        min_gap_pct: float = 2.0,
        min_rvol: float = 1.5,
        min_price: float = 5.0,
        min_volume: int = 500_000,
        limit: int = 50,
        exchanges: list[str] | None = None,
    ) -> dict[str, Any]:
        """Scan for stocks gapping up with elevated relative volume.

        Directly useful as an ORB candidate pre-filter: returns symbols with
        gap > min_gap_pct% and relative volume > min_rvol at market open.
        source_type=PUBLIC_OBSERVATION — no account scope. Cached 5 minutes.

        Args:
            min_gap_pct: Minimum gap percentage (default 2.0 = 2%)
            min_rvol: Minimum 10-day relative volume multiplier (default 1.5)
            min_price: Minimum share price filter (default $5)
            min_volume: Minimum daily volume (default 500,000)
            limit: Max results to return (default 50)
            exchanges: Exchanges to scan (default: NASDAQ, NYSE, AMEX)
        """
        if exchanges is None:
            exchanges = ["NASDAQ", "NYSE", "AMEX"]

        cache_key = (
            f"tv_gap:{min_gap_pct}:{min_rvol}:{min_price}:{min_volume}:{limit}:{sorted(exchanges)}"
        )
        now = time.monotonic()
        if cache_key in _CACHE:
            ts, cached = _CACHE[cache_key]
            if now - ts < _CACHE_TTL:
                return {**cached, "cache_age_seconds": int(now - ts)}

        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None, _run_scan_sync, min_gap_pct, min_rvol, min_price, min_volume, limit, exchanges
        )
        result["source_type"] = "PUBLIC_OBSERVATION"
        result["retrieved_at"] = _now_utc_str()
        result["filters"] = {
            "min_gap_pct": min_gap_pct,
            "min_rvol": min_rvol,
            "min_price": min_price,
            "min_volume": min_volume,
            "exchanges": exchanges,
        }

        _CACHE[cache_key] = (now, result)
        return {**result, "cache_age_seconds": 0}
