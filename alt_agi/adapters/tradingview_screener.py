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
from datetime import datetime, UTC
from typing import Any, Literal
from zoneinfo import ZoneInfo

from alt_agi.contracts.core import SourceType
from alt_agi.adapters.data_errors import (
    cache_get,
    cache_put,
    data_error,
    error_from_exception,
    with_errors,
)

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
    return datetime.now(UTC).isoformat()


_ET = ZoneInfo("America/New_York")
_FULL_SET_LIMIT = 3000  # fetch-all for local ranking; matching sets after floors are far smaller

SessionPhase = Literal["premarket", "regular"]


def current_session_phase(now: datetime | None = None) -> SessionPhase:
    """Return "premarket" before 09:30 ET on any day, else "regular".

    Before the open, TradingView's daily-bar columns (gap, change, volume,
    relative_volume_10d_calc) still describe the PREVIOUS session. Only the
    premarket_* columns describe today. Callers use this to pick which columns
    represent "today's gap".
    """
    now_et = (now or datetime.now(UTC)).astimezone(_ET)
    open_et = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
    return "premarket" if now_et < open_et else "regular"


def _run_scan_sync(
    min_gap_pct: float,
    min_rvol: float,
    min_price: float,
    min_volume: int,
    limit: int,
    exchanges: list[str],
    phase: SessionPhase | None = None,
    min_premarket_volume: int = 10_000,
    min_atr: float = 0.0,
    min_premarket_dollar_volume: float = 0.0,
    sort_by: Literal["gap", "premarket_rvol"] = "gap",
) -> dict[str, Any]:
    """Synchronous TradingView scan — called in thread executor.

    sort_by="premarket_rvol" (premarket phase): rank by premarket volume ÷ 10-day
        average daily volume — the best pre-open proxy for opening-range RVOL,
        which is the primary ORB selection feature (Zarattini et al., SSRN 4729284).
        The gap is then only a floor (min_gap_pct). TradingView cannot sort on a
        ratio, so the full filtered set is fetched and sorted locally before
        `limit` is applied.
    min_premarket_dollar_volume: premarket shares × premarket price floor
        (applied locally — TradingView cannot filter on a product).

    phase="premarket": today's gap = premarket_change (premarket last vs prior
        close), filtered by premarket_volume. relative_volume is returned as None
        because TradingView's RVOL column is the prior session's value pre-open;
        the prior value is kept in prior_session_relative_volume.
    phase="regular": today's gap = gap (today's open vs prior close) and RVOL is
        today's.
    In both phases `close` is the latest price (prior close pre-open) and is used
    as the price floor; liquidity uses the 10-day average volume because
    intraday `volume` is tiny right after the open.
    """
    try:
        from tradingview_screener import Query, col  # noqa: PLC0415
    except ImportError:
        return with_errors(
            {
                "available": False,
                "results": [],
                "limitations": ["TRADINGVIEW_SCREENER_NOT_INSTALLED: pip install tradingview-screener"],
            },
            [
                data_error(
                    "tradingview",
                    "unavailable",
                    "tradingview-screener is not installed",
                    retryable=False,
                    absence="gappers or movers",
                    reason="not_installed",
                )
            ],
        )

    phase = phase or current_session_phase()
    gap_field = "premarket_change" if phase == "premarket" else "gap"
    local_rank = sort_by == "premarket_rvol" and phase == "premarket"

    try:
        # Query.where() REPLACES the filter list on each call (it does not append),
        # so every filter must be passed in a single where() call. Chaining
        # .where() silently drops all but the last filter — which previously let
        # OTC sub-penny symbols with 9900% "gaps" flood the scan.
        filters = [
            col("exchange").isin(exchanges),
            col("type") == "stock",
            col("is_primary") == True,  # noqa: E712
            col("close") >= min_price,
            col("average_volume_10d_calc") >= min_volume,
        ]
        if min_atr > 0:
            filters.append(col("ATR") >= min_atr)
        if min_gap_pct > 0:
            filters.append(col(gap_field) >= min_gap_pct)
        if phase == "premarket":
            if min_premarket_volume > 0:
                filters.append(col("premarket_volume") >= min_premarket_volume)
        elif min_rvol > 0:
            filters.append(col("relative_volume_10d_calc") >= min_rvol)

        q = (
            Query()
            .select(
                "name",
                "close",
                "open",
                "gap",
                "change",
                "relative_volume_10d_calc",
                "volume",
                "average_volume_10d_calc",
                "market_cap_basic",
                "EMA20",
                "EMA50",
                "RSI",
                "ATR",
                "premarket_close",
                "premarket_change",
                "premarket_gap",
                "premarket_volume",
                "sector",
            )
            .where(*filters)
            .order_by(gap_field, ascending=False)
            # Local sorting/filtering needs the whole filtered set; otherwise TradingView's limit applies.
            .limit(_FULL_SET_LIMIT if (local_rank or min_premarket_dollar_volume > 0) else limit)
        )

        count, raw = q.get_scanner_data()
        results = []
        for _, row in raw.iterrows():
            tv_rvol = _safe_float(row.get("relative_volume_10d_calc"))
            results.append(
                {
                    "symbol": row.get("name"),
                    "close": _safe_float(row.get("close")),
                    "open": _safe_float(row.get("open")),
                    "gap_pct": _safe_float(row.get(gap_field)),
                    "gap_basis": gap_field,
                    "session_phase": phase,
                    "prior_session_gap_pct": _safe_float(row.get("gap")) if phase == "premarket" else None,
                    "change_pct": _safe_float(row.get("change")),
                    "relative_volume": None if phase == "premarket" else tv_rvol,
                    "prior_session_relative_volume": tv_rvol if phase == "premarket" else None,
                    "volume": int(v) if (v := _safe_float(row.get("volume"))) is not None else None,
                    "avg_volume_10d": int(v)
                    if (v := _safe_float(row.get("average_volume_10d_calc"))) is not None
                    else None,
                    "market_cap": _safe_float(row.get("market_cap_basic")),
                    "rsi": _safe_float(row.get("RSI")),
                    "atr": _safe_float(row.get("ATR")),
                    "ema20": _safe_float(row.get("EMA20")),
                    "ema50": _safe_float(row.get("EMA50")),
                    "premarket_close": _safe_float(row.get("premarket_close")),
                    "premarket_change_pct": _safe_float(row.get("premarket_change")),
                    "premarket_gap_pct": _safe_float(row.get("premarket_gap")),
                    "premarket_volume": _safe_float(row.get("premarket_volume")),
                    "sector": (
                        str(row.get("sector"))
                        if row.get("sector") not in (None, "") and str(row.get("sector")) != "nan"
                        else None
                    ),
                }
            )
            r = results[-1]
            pm_vol, pm_px, adv = r["premarket_volume"], r["premarket_close"] or r["close"], r["avg_volume_10d"]
            r["premarket_dollar_volume"] = pm_vol * pm_px if pm_vol is not None and pm_px else None
            r["premarket_rvol"] = pm_vol / adv if pm_vol is not None and adv else None

        if min_premarket_dollar_volume > 0:
            results = [r for r in results if (r.get("premarket_dollar_volume") or 0) >= min_premarket_dollar_volume]
        if local_rank:
            results.sort(key=lambda r: r.get("premarket_rvol") or 0.0, reverse=True)
        results = results[:limit]

        return {
            "available": True,
            "results": results,
            "total_matching": count,
            "returned": len(results),
            "session_phase": phase,
            "gap_basis": gap_field,
            "sorted_by": "premarket_rvol" if local_rank else gap_field,
            "limitations": [],
        }

    except Exception as exc:
        logger.debug("TradingView scan failed: %s", exc)
        return with_errors(
            {
                "available": False,
                "results": [],
                "limitations": [f"TRADINGVIEW_SCREENER_ERROR: {type(exc).__name__}: {exc}"],
            },
            [error_from_exception("tradingview", exc, absence="gappers or movers")],
        )


def clean_scan_rows(
    results: list[dict[str, Any]],
    *,
    min_price: float,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Drop individual rows that cannot be valid candidates; keep everything else.

    Removes only rows with no symbol, no gap value, or a price under min_price.
    No cap on candidate count or gap size — a quiet morning with one mover or a
    legitimate +400% gapper must still pass through.
    Returns (kept_rows, dropped_counts_by_reason).
    """
    kept: list[dict[str, Any]] = []
    dropped = {"no_symbol": 0, "no_gap": 0, "below_min_price": 0}
    for r in results:
        if not r.get("symbol"):
            dropped["no_symbol"] += 1
        elif r.get("gap_pct") is None:
            dropped["no_gap"] += 1
        elif (r.get("close") or 0) < min_price:
            dropped["below_min_price"] += 1
        else:
            kept.append(r)
    return kept, dropped


def scan_filters_look_broken(results: list[dict[str, Any]], *, min_price: float) -> bool:
    """True when most rows violate the price floor — the signature of upstream
    filters being silently dropped (as with the chained Query.where() bug).
    Used to decide whether a stored scan must be superseded."""
    if not results:
        return False
    below = sum(1 for r in results if (r.get("close") or 0) < min_price)
    return below * 2 > len(results)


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
        phase: SessionPhase | None = None,
        min_premarket_volume: int = 10_000,
    ) -> dict[str, Any]:
        """Scan for stocks gapping up with elevated relative volume.

        Session-aware: before 09:30 ET the gap is premarket_change (today's
        premarket move) and RVOL is not filtered (TradingView's RVOL is the prior
        session's pre-open). From 09:30 ET the gap is today's open gap.

        Directly useful as an ORB candidate pre-filter: returns symbols with
        gap > min_gap_pct% and relative volume > min_rvol at market open.
        source_type=PUBLIC_OBSERVATION — no account scope. Cached 5 minutes.

        Args:
            min_gap_pct: Minimum gap percentage (default 2.0 = 2%)
            min_rvol: Minimum 10-day relative volume multiplier (default 1.5)
            min_price: Minimum share price filter (default $5)
            min_volume: Minimum 10-day average daily volume (default 500,000)
            limit: Max results to return (default 50)
            exchanges: Exchanges to scan (default: NASDAQ, NYSE, AMEX)
        """
        if exchanges is None:
            exchanges = ["NASDAQ", "NYSE", "AMEX"]

        phase = phase or current_session_phase()
        cache_key = (
            f"tv_gap:{phase}:{min_gap_pct}:{min_rvol}:{min_price}:{min_volume}:"
            f"{min_premarket_volume}:{limit}:{sorted(exchanges)}"
        )
        now = time.monotonic()
        cached = cache_get(_CACHE, cache_key, now, _CACHE_TTL)
        if cached is not None:
            return cached

        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None,
            _run_scan_sync,
            min_gap_pct,
            min_rvol,
            min_price,
            min_volume,
            limit,
            exchanges,
            phase,
            min_premarket_volume,
        )
        result["source_type"] = SourceType.PUBLIC_OBSERVATION.value
        result["retrieved_at"] = _now_utc_str()
        result["filters"] = {
            "min_gap_pct": min_gap_pct,
            "min_rvol": min_rvol,
            "min_price": min_price,
            "min_volume": min_volume,
            "min_premarket_volume": min_premarket_volume,
            "exchanges": exchanges,
        }
        kept, dropped = clean_scan_rows(result.get("results", []), min_price=min_price)
        if any(dropped.values()):
            result["results"] = kept
            result["returned"] = len(kept)
            result.setdefault("limitations", []).append(f"SCAN_ROWS_DROPPED: {dropped}")

        if result.get("available", True) or result.get("data_errors"):
            # a typed failure is cached only for its backoff window and keeps its
            # data_errors — it is never served as "no movers"
            cache_put(_CACHE, cache_key, now, result, _CACHE_TTL)
        return {**result, "cache_age_seconds": 0}
