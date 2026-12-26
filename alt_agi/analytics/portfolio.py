"""Portfolio analytics — exposure, concentration, correlations."""

from __future__ import annotations

from decimal import Decimal
from collections.abc import Sequence


def _d(x) -> Decimal:
    return Decimal(str(x))


def _price(p: dict) -> Decimal:
    """Normalize price field: accepts price, current_price, avg_cost."""
    for key in ("price", "current_price", "avg_cost"):
        if p.get(key) is not None:
            return _d(p[key])
    raise KeyError(f"position missing price field (tried price/current_price/avg_cost): {list(p.keys())}")


def _qty(p: dict) -> Decimal:
    """Normalize quantity field: accepts quantity, qty."""
    for key in ("quantity", "qty"):
        if p.get(key) is not None:
            return _d(p[key])
    raise KeyError(f"position missing quantity field (tried quantity/qty): {list(p.keys())}")


def _notional(p: dict) -> Decimal:
    """Position value: ``notional`` or ``market_value`` when given, otherwise price times quantity."""
    for key in ("notional", "market_value"):
        if p.get(key) is not None:
            return _d(p[key])
    return _price(p) * _qty(p)


def gross_exposure(positions: Sequence[dict]) -> Decimal:
    """Sum of |notional| for all positions. notional = price * qty."""
    return sum((abs(_notional(p)) for p in positions), Decimal(0))


def net_exposure(positions: Sequence[dict]) -> Decimal:
    """Long notional minus short notional."""
    total = Decimal(0)
    for p in positions:
        notional = _notional(p)
        if p.get("side") == "short":
            total -= abs(notional)
        else:
            total += abs(notional)
    return total


def position_weights(positions: Sequence[dict], equity: Decimal) -> dict[str, Decimal]:
    """Symbol → weight as fraction of equity. Returns {} if equity is 0."""
    if equity == 0:
        return {}
    return {p["symbol"]: abs(_notional(p)) / equity for p in positions}


def sector_weights(positions: Sequence[dict], sectors: dict[str, str], equity: Decimal) -> dict[str, Decimal]:
    """Sector → aggregate notional weight. Unknown sector → 'UNKNOWN'."""
    weights: dict[str, Decimal] = {}
    if equity == 0:
        return weights
    for p in positions:
        sector = sectors.get(p["symbol"], "UNKNOWN")
        notional = abs(_notional(p))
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
        cov = sum((_d(a) - mean_a) * (_d(b) - mean_b) for a, b in zip(returns_a, returns_b, strict=False)) / _d(n)
        var_a = sum((_d(a) - mean_a) ** 2 for a in returns_a) / _d(n)
        var_b = sum((_d(b) - mean_b) ** 2 for b in returns_b) / _d(n)
        if var_a == 0 or var_b == 0:
            return Decimal("NaN")
        return cov / (var_a.sqrt() * var_b.sqrt())
