"""Portfolio analytics — exposure, concentration, correlations."""
from __future__ import annotations

from decimal import Decimal
from typing import Sequence


def _d(x) -> Decimal:
    return Decimal(str(x))


def gross_exposure(positions: Sequence[dict]) -> Decimal:
    """Sum of |notional| for all positions. notional = price * qty."""
    return sum(abs(_d(p.get("notional") or _d(p["price"]) * _d(p["quantity"]))) for p in positions)


def net_exposure(positions: Sequence[dict]) -> Decimal:
    """Long notional minus short notional."""
    total = Decimal(0)
    for p in positions:
        notional = _d(p.get("notional") or _d(p["price"]) * _d(p["quantity"]))
        if p.get("side") == "short":
            total -= abs(notional)
        else:
            total += abs(notional)
    return total


def position_weights(positions: Sequence[dict], equity: Decimal) -> dict[str, Decimal]:
    """Symbol → weight as fraction of equity. Returns {} if equity is 0."""
    if equity == 0:
        return {}
    return {
        p["symbol"]: abs(_d(p.get("notional") or _d(p["price"]) * _d(p["quantity"]))) / equity
        for p in positions
    }


def sector_weights(positions: Sequence[dict], sectors: dict[str, str], equity: Decimal) -> dict[str, Decimal]:
    """Sector → aggregate notional weight. Unknown sector → 'UNKNOWN'."""
    weights: dict[str, Decimal] = {}
    if equity == 0:
        return weights
    for p in positions:
        sector = sectors.get(p["symbol"], "UNKNOWN")
        notional = abs(_d(p.get("notional") or _d(p["price"]) * _d(p["quantity"])))
        weights[sector] = weights.get(sector, Decimal(0)) + notional / equity
    return weights


def max_concentration(weights: dict[str, Decimal]) -> Decimal:
    """Largest single position weight. NaN if empty."""
    if not weights:
        return Decimal("NaN")
    return max(weights.values())


def return_correlation(returns_a: Sequence[Decimal], returns_b: Sequence[Decimal]) -> Decimal:
    """Pearson correlation coefficient. NaN if std is 0 or fewer than 2 observations."""
    n = len(returns_a)
    if n != len(returns_b) or n < 2:
        return Decimal("NaN")
    with __import__("decimal").localcontext() as ctx:
        ctx.prec = 60
        mean_a = sum(returns_a) / _d(n)
        mean_b = sum(returns_b) / _d(n)
        cov = sum((_d(a) - mean_a) * (_d(b) - mean_b) for a, b in zip(returns_a, returns_b)) / _d(n)
        var_a = sum((_d(a) - mean_a) ** 2 for a in returns_a) / _d(n)
        var_b = sum((_d(b) - mean_b) ** 2 for b in returns_b) / _d(n)
        if var_a == 0 or var_b == 0:
            return Decimal("NaN")
        return cov / (var_a.sqrt() * var_b.sqrt())
