"""Drift of book weights from stored targets.

Cash is its own sleeve. A position with no instrument class is equity.
An option contract is not a sleeve. A missing mark leaves that sleeve unset.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from alt_agi.contracts.allocation import AllocationDrift, AllocationPolicy, SleeveDrift
from alt_agi.contracts.book import EquityBook

_Sleeve = Literal["equity", "bond", "etf", "cash"]
_ORDER: tuple[_Sleeve, ...] = ("equity", "bond", "etf", "cash")


def build_allocation_drift(
    *,
    policy: AllocationPolicy,
    book: EquityBook | None,
    marks: dict[str, Decimal],
) -> dict[str, Any]:
    """Return the stored typed output. No target is filled in."""
    actual = _actual(book, marks)
    targets = {row.sleeve: row for row in policy.sleeves}
    names: list[_Sleeve] = []
    for name in _ORDER:
        weight = actual.get(name) or Decimal(0)
        if name in targets or weight > 0:
            names.append(name)
    rows = [_row(name, actual.get(name), targets.get(name)) for name in names]
    inside = all(row.inside_band for row in rows) if rows else False
    drift = AllocationDrift(sleeves=rows, inside_band=inside, clean=inside)
    return drift.model_dump(mode="json")


def _actual(book: EquityBook | None, marks: dict[str, Decimal]) -> dict[str, Decimal | None]:
    if book is None:
        return {}
    values: dict[str, Decimal] = {"cash": book.cash}
    blocked: set[str] = set()
    for row in book.positions:
        if row.contract is not None or row.side != "long":
            continue
        sleeve = row.instrument_class or "equity"
        if row.symbol not in marks:
            blocked.add(sleeve)
            continue
        values[sleeve] = values.get(sleeve, Decimal(0)) + row.quantity * marks[row.symbol]
    if blocked or any(value < 0 for value in values.values()):
        return {name: None for name in values}
    gross = sum(values.values(), Decimal(0))
    if gross <= 0:
        return {name: None for name in values}
    return {name: value / gross for name, value in values.items()}


def _row(name: str, actual: Decimal | None, target: Any) -> SleeveDrift:
    if target is None or actual is None:
        return SleeveDrift(sleeve=name, actual=None if actual is None else _num(actual), inside_band=False)
    inside = abs(actual - target.target) <= target.band
    return SleeveDrift(
        sleeve=name,
        actual=_num(actual),
        target=_num(target.target),
        band=_num(target.band),
        inside_band=inside,
    )


def _num(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"
