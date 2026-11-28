"""Execution analytics — slippage, fill ratios, latency, outcome summaries.

Signed slippage convention:
  BUY:  adverse = fill_price > reference_price (paid more than expected)
  SELL: adverse = fill_price < reference_price (received less than expected)
  Positive slippage = adverse for the trader.
"""
from __future__ import annotations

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
