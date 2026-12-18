"""Risk analytics — position sizing and halt-signal evaluation."""

from __future__ import annotations

from decimal import Decimal
from typing import Any


def _d(x: Any) -> Decimal:
    return Decimal(str(x))


def kelly_position_size(
    account_equity: Decimal,
    risk_per_trade_pct: Decimal,
    entry_price: Decimal,
    stop_loss: Decimal,
    max_fraction_cap: Decimal = Decimal("0.10"),
) -> dict[str, Any]:
    """ATR-based Kelly position size capped at max_fraction_cap of equity.

    Args:
        account_equity: Total account equity in dollars.
        risk_per_trade_pct: Maximum risk fraction (e.g. Decimal("0.01") = 1%).
        entry_price: Intended entry price.
        stop_loss: Hard stop price.
        max_fraction_cap: Maximum position as fraction of equity (default 10%).

    Returns:
        {stop_distance, risk_dollars, max_shares, max_notional, kelly_fraction,
         capped, methodology_id}
    """
    stop_distance = abs(entry_price - stop_loss)
    if stop_distance == 0:
        return {
            "stop_distance": "0",
            "risk_dollars": "0",
            "max_shares": 0,
            "max_notional": "0",
            "kelly_fraction": "0",
            "capped": False,
            "methodology_id": "position-size-v1",
            "error": "stop_distance is zero — cannot size position",
        }

    risk_dollars = account_equity * risk_per_trade_pct
    raw_shares = risk_dollars / stop_distance
    raw_notional = raw_shares * entry_price
    raw_fraction = raw_notional / account_equity

    capped = raw_fraction > max_fraction_cap
    if capped:
        capped_notional = account_equity * max_fraction_cap
        final_shares = int(capped_notional / entry_price)
        final_notional = _d(final_shares) * entry_price
    else:
        final_shares = int(raw_shares)
        final_notional = _d(final_shares) * entry_price

    return {
        "stop_distance": str(stop_distance.quantize(Decimal("0.01"))),
        "risk_dollars": str(risk_dollars.quantize(Decimal("0.01"))),
        "max_shares": final_shares,
        "max_notional": str(final_notional.quantize(Decimal("0.01"))),
        "kelly_fraction": str(raw_fraction.quantize(Decimal("0.0001"))),
        "capped": capped,
        "methodology_id": "position-size-v1",
    }
