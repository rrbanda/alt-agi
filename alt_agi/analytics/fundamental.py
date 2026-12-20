"""Build a fundamental review from a stored thesis, the book, and given facts.

Marks and results are supplied. A missing mark leaves the weight unset. The
thesis string is copied through unchanged. No rating is produced.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.fundamental import FundamentalReview, FundamentalThesis

_CHANGES = (("filing", "filing"), ("guidance", "guidance"), ("earnings", "earnings"))


def _changes(facts: dict[str, str], reviewed: date) -> list[str]:
    labels: list[str] = []
    for key, label in _CHANGES:
        if key in facts and date.fromisoformat(facts[key]) > reviewed:
            labels.append(label)
    return labels


def _ahead(holding: Decimal | None, benchmark: Decimal | None) -> bool | None:
    if holding is None or benchmark is None:
        return None
    return holding > benchmark


def build_fundamental_review(
    *,
    thesis: FundamentalThesis,
    book: EquityBook | None,
    marks: dict[str, Decimal],
    facts: dict[str, str],
    holding_result: Decimal | None = None,
    benchmark_result: Decimal | None = None,
) -> dict[str, Any]:
    """Return the stored typed output. Weight is mark value over cash plus marked holdings."""
    positions = [row for row in (book.positions if book else []) if row.contract is None and row.side == "long"]
    held = sum((row.quantity for row in positions if row.symbol == thesis.symbol), Decimal(0))
    weight = _weight(book, positions, marks, thesis.symbol)
    changes = _changes(facts, thesis.reviewed_as_of)
    ahead = _ahead(holding_result, benchmark_result)
    review = FundamentalReview(
        symbol=thesis.symbol,
        thesis=thesis.thesis,
        benchmark=thesis.benchmark,
        changed=bool(changes),
        changes=changes,
        weight=None if weight is None else _num(weight),
        max_weight=_num(thesis.max_weight),
        weight_breach=weight is not None and weight > thesis.max_weight,
        holding_result=None if holding_result is None else _num(holding_result),
        benchmark_result=None if benchmark_result is None else _num(benchmark_result),
        ahead_of_benchmark=ahead,
        position_open=held > 0,
        clean=held == 0,
    )
    return review.model_dump(mode="json")


def _weight(
    book: EquityBook | None,
    positions: list[Any],
    marks: dict[str, Decimal],
    symbol: str,
) -> Decimal | None:
    if book is None or any(row.symbol not in marks for row in positions):
        return None
    gross = book.cash + sum((row.quantity * marks[row.symbol] for row in positions), Decimal(0))
    if gross <= 0:
        return None
    held = sum((row.quantity for row in positions if row.symbol == symbol), Decimal(0))
    return held * marks[symbol] / gross if symbol in marks else None


def _num(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"
