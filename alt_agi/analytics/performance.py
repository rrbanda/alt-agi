"""Performance analytics — trade statistics, expectancy, drawdown, returns.

All monetary inputs must be Decimal.
Unknown/unavailable costs must remain None — never coerced to zero.
Undefined ratios remain None with a documented reason.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Sequence


def _d(x) -> Decimal:
    return Decimal(str(x))


def trade_statistics(trades: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Compute closed-trade statistics.

    Each trade dict requires: gross_pnl (Decimal), net_pnl (Decimal | None),
                               costs_known (bool).

    Returns:
        closed_trade_count, win_count, loss_count, breakeven_count,
        gross_realized_pnl, net_realized_pnl (None if any costs unknown),
        avg_win_gross, avg_loss_gross (None if no wins/losses),
        win_rate (None if 0 trades),
        expectancy_gross (mean trade gross P&L, None if 0 trades),
        profit_factor (None if gross_loss == 0),
        all_costs_known.
    """
    n = len(trades)
    if n == 0:
        return {
            "closed_trade_count": 0,
            "win_count": 0,
            "loss_count": 0,
            "breakeven_count": 0,
            "gross_realized_pnl": Decimal(0),
            "net_realized_pnl": None,
            "avg_win_gross": None,
            "avg_loss_gross": None,
            "win_rate": None,
            "expectancy_gross": None,
            "profit_factor": None,
            "all_costs_known": True,
        }

    wins, losses, breakevens = [], [], []
    gross_total = Decimal(0)
    net_total: Decimal | None = Decimal(0)
    all_costs_known = True

    for t in trades:
        g = _d(t["gross_pnl"])
        gross_total += g
        if g > 0:
            wins.append(g)
        elif g < 0:
            losses.append(g)
        else:
            breakevens.append(g)

        if not t.get("costs_known", False):
            all_costs_known = False
        if net_total is not None and t.get("net_pnl") is not None:
            net_total += _d(t["net_pnl"])
        else:
            net_total = None

    win_rate = _d(len(wins)) / _d(n)
    expectancy = gross_total / _d(n)
    avg_win = sum(wins) / _d(len(wins)) if wins else None
    avg_loss = sum(losses) / _d(len(losses)) if losses else None
    gross_loss = sum(losses)
    profit_factor = (sum(wins) / abs(gross_loss)) if losses and sum(wins) >= 0 else None

    return {
        "closed_trade_count": n,
        "win_count": len(wins),
        "loss_count": len(losses),
        "breakeven_count": len(breakevens),
        "gross_realized_pnl": gross_total,
        "net_realized_pnl": net_total if all_costs_known else None,
        "avg_win_gross": avg_win,
        "avg_loss_gross": avg_loss,
        "win_rate": win_rate,
        "expectancy_gross": expectancy,
        "profit_factor": profit_factor,
        "all_costs_known": all_costs_known,
    }


def maximum_drawdown(equity_curve: Sequence[Decimal]) -> Decimal:
    """Maximum drawdown as a positive fraction [0, 1].

    MDD = max((peak - trough) / peak) over the equity curve.
    Returns 0 if the curve is monotonically increasing or has < 2 points.
    """
    if len(equity_curve) < 2:
        return Decimal(0)
    peak = _d(equity_curve[0])
    mdd = Decimal(0)
    for eq in equity_curve[1:]:
        eq = _d(eq)
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = (peak - eq) / peak
            if dd > mdd:
                mdd = dd
    return mdd


def cash_flow_aware_return(
    equity_start: Decimal,
    equity_end: Decimal,
    deposits: Decimal,
    withdrawals: Decimal,
) -> Decimal | None:
    """Modified Dietz return, adjusting for external cash flows.

    Assumes cash flows occur at the midpoint of the period.
    Returns None if starting equity is zero (undefined).

    Formula: (end - start - net_flows) / (start + net_flows/2)
    """
    if equity_start == 0:
        return None
    net_flows = deposits - withdrawals
    denominator = equity_start + net_flows / 2
    if denominator == 0:
        return None
    return (equity_end - equity_start - net_flows) / denominator
