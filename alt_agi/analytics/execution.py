"""Execution analytics — slippage, fill ratios, latency, outcome summaries, market impact.

Signed slippage convention:
  BUY:  adverse = fill_price > reference_price (paid more than expected)
  SELL: adverse = fill_price < reference_price (received less than expected)
  Positive slippage = adverse for the trader.
"""

from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal
from typing import Any


def _d(x) -> Decimal:
    return Decimal(str(x))


def slippage_bps(
    reference_price: Decimal,
    fill_price: Decimal,
    side: str,  # 'buy' or 'sell'
) -> Decimal:
    """Signed slippage in basis points (100 bps = 1%).

    Positive = adverse. Zero for exact fill.
    Raises ValueError for non-positive reference_price.
    """
    if reference_price <= 0:
        raise ValueError("reference_price must be positive")
    if side.lower() == "buy":
        raw = fill_price - reference_price
    elif side.lower() == "sell":
        raw = reference_price - fill_price
    else:
        raise ValueError(f"side must be 'buy' or 'sell', got {side!r}")
    return (raw / reference_price) * _d("10000")


def fill_ratio(filled_qty: Decimal, requested_qty: Decimal) -> Decimal:
    """filled / requested. NaN if requested_qty is 0."""
    if requested_qty == 0:
        return Decimal("NaN")
    return filled_qty / requested_qty


def execution_latency_seconds(submitted_at: datetime, filled_at: datetime) -> Decimal:
    """Wall-clock latency in seconds from submission to fill."""
    delta = filled_at - submitted_at
    return _d(delta.total_seconds())


def cumulative_fill(cumulative_filled_qty: Decimal) -> Decimal:
    """Return cumulative filled quantity as-is.

    Callers must pass the broker's cumulative_qty, NOT an incremental fill.
    Incremental fills must NOT be summed independently.
    """
    return cumulative_filled_qty


def market_impact_estimate_bps(
    participation_rate: float,
    daily_volatility_pct: float,
    k: float = 0.5,
) -> Decimal:
    """Square-root market impact model — estimated cost in basis points.

    Impact = k × σ × √(participation_rate) × 10000 bps.

    Calibrated to US equities (Almgren-Chriss variant). Use for pre-trade
    sizing decisions during the OR window (09:30–09:45 ET), where liquidity
    is concentrated in the opening print. For ADV < 500K, actual impact
    will typically exceed this estimate.

    Args:
        participation_rate:    shares_to_trade / avg_daily_volume (e.g. 0.005 = 0.5% ADV)
        daily_volatility_pct:  daily σ as a decimal (e.g. 0.02 = 2% daily vol).
                               ATR / price is an acceptable proxy.
        k:                     impact constant (~0.5 for liquid US equities).

    Returns:
        Estimated adverse market impact in basis points (always non-negative).

    Raises:
        ValueError: if daily_volatility_pct ≤ 0 or participation_rate < 0.
    """
    if daily_volatility_pct <= 0:
        raise ValueError("daily_volatility_pct must be positive")
    if participation_rate < 0:
        raise ValueError("participation_rate must be non-negative")
    if participation_rate == 0:
        return Decimal("0")
    raw = k * daily_volatility_pct * math.sqrt(participation_rate) * 10000
    return Decimal(str(round(raw, 2)))


def order_outcome_summary(orders: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate order outcome metrics from a list of order records.

    Each order dict must have: side, status, requested_qty, filled_qty,
    reference_price (optional), fill_price (optional).

    Returns:
        total_orders, filled, partially_filled, rejected, cancelled,
        fill_ratio_mean, avg_slippage_bps (None if no reference prices),
        no_fill_rate.
    """
    total = len(orders)
    if total == 0:
        return {
            "total_orders": 0,
            "filled": 0,
            "partially_filled": 0,
            "rejected": 0,
            "cancelled": 0,
            "fill_ratio_mean": None,
            "avg_adverse_slippage_bps": None,
            "no_fill_rate": None,
        }

    filled = 0
    partial = 0
    rejected = 0
    cancelled = 0
    fill_ratios: list[Decimal] = []
    slippages: list[Decimal] = []

    for o in orders:
        status = o.get("status", "").lower()
        req = _d(o.get("requested_qty") or 0)
        done = _d(o.get("filled_qty") or 0)

        if req > 0:
            fr = fill_ratio(done, req)
            fill_ratios.append(fr)

        if status in ("filled",):
            filled += 1
        elif status in ("partially_filled", "partial_fill"):
            partial += 1
        elif status in ("rejected",):
            rejected += 1
        elif status in ("cancelled", "canceled"):
            cancelled += 1

        ref = o.get("reference_price")
        fp = o.get("fill_price")
        side = o.get("side", "")
        if ref and fp and side and done > 0:
            try:
                s = slippage_bps(_d(ref), _d(fp), side)
                slippages.append(s)
            except (ValueError, Exception):
                pass

    no_fill_rate = _d(total - filled - partial) / _d(total) if total else Decimal("NaN")
    fr_mean = sum(fill_ratios) / _d(len(fill_ratios)) if fill_ratios else None
    slip_mean = sum(slippages) / _d(len(slippages)) if slippages else None

    return {
        "total_orders": total,
        "filled": filled,
        "partially_filled": partial,
        "rejected": rejected,
        "cancelled": cancelled,
        "fill_ratio_mean": fr_mean,
        "avg_adverse_slippage_bps": slip_mean,
        "no_fill_rate": no_fill_rate,
    }


_OUTCOME_BY_STATUS = {
    "filled": "FILLED",
    "partially_filled": "PARTIALLY_FILLED",
    "partial_fill": "PARTIALLY_FILLED",
    "rejected": "REJECTED",
    "cancelled": "CANCELLED",
    "canceled": "CANCELLED",
    "new": "OPEN",
    "accepted": "OPEN",
    "pending_new": "OPEN",
    "submitted": "OPEN",
}


def _parse_dt(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v if v.tzinfo is not None else None
    if isinstance(v, str) and v:
        try:
            dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt if dt.tzinfo is not None else None
    return None


def per_order_metrics(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One execution-quality row per order (ExecutionAnalysis.orders shape).

    fill_ratio is None when requested_qty is 0/missing; slippage_bps is None
    without a positive reference price or a fill; latency_seconds is None unless
    both submitted_at and filled_at are timezone-aware timestamps.
    """
    rows: list[dict[str, Any]] = []
    for o in orders:
        req = _d(o.get("requested_qty") or 0)
        done = _d(o.get("filled_qty") or 0)
        side = str(o.get("side") or "")
        ref = o.get("reference_price")
        fp = o.get("fill_price")
        slip: Decimal | None = None
        if ref and fp and side and done > 0:
            try:
                slip = slippage_bps(_d(ref), _d(fp), side)
            except (ValueError, ArithmeticError):
                slip = None
        sub, fil = _parse_dt(o.get("submitted_at")), _parse_dt(o.get("filled_at"))
        latency = execution_latency_seconds(sub, fil) if sub and fil else None
        rows.append(
            {
                "order_id": o.get("order_id"),
                "symbol": o.get("symbol", ""),
                "side": side,
                "outcome": _OUTCOME_BY_STATUS.get(str(o.get("status", "")).lower(), "UNKNOWN"),
                "requested_qty": req if o.get("requested_qty") is not None else None,
                "filled_qty": done if o.get("filled_qty") is not None else None,
                "fill_ratio": fill_ratio(done, req) if req > 0 else None,
                "reference_price": _d(ref) if ref else None,
                "fill_price": _d(fp) if fp else None,
                "slippage_bps": slip,
                "latency_seconds": latency,
            }
        )
    return rows


def execution_quality_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-order rows: worst slippage and latency mean/max (None when absent)."""
    slips = [r["slippage_bps"] for r in rows if r.get("slippage_bps") is not None]
    lats = [r["latency_seconds"] for r in rows if r.get("latency_seconds") is not None]
    return {
        "max_adverse_slippage_bps": max(slips) if slips else None,
        "mean_latency_seconds": (sum(lats) / _d(len(lats))) if lats else None,
        "max_latency_seconds": max(lats) if lats else None,
    }
