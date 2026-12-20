"""Trailing return of the risk sleeve against the stored threshold.

Stay when the return is above the threshold. Rotate when it is not.
Too few closes leaves the decision unspecified. No sleeve is chosen here.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from alt_agi.contracts.tactical import TacticalRule, TacticalSignal


def build_tactical_signal(*, rule: TacticalRule, bars: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the stored typed output. The defensive symbol is the one on the rule."""
    trailing = _trailing(bars, rule)
    decision: Literal["stay", "rotate", "unspecified"]
    if trailing is None:
        decision = "unspecified"
    elif trailing > rule.threshold:
        decision = "stay"
    else:
        decision = "rotate"
    signal = TacticalSignal(
        risk_symbol=rule.risk_symbol,
        defensive_symbol=rule.defensive_symbol,
        lookback_sessions=rule.lookback_sessions,
        trailing_return=None if trailing is None else _num(trailing),
        threshold=_num(rule.threshold),
        decision=decision,
        clean=decision == "stay",
    )
    return signal.model_dump(mode="json")


def _trailing(bars: list[dict[str, Any]], rule: TacticalRule) -> Decimal | None:
    closes = _closes(bars, rule.risk_symbol)
    need = rule.lookback_sessions + 1
    if closes is None or len(closes) < need:
        return None
    start, end = closes[-need], closes[-1]
    if start <= 0:
        return None
    return end / start - 1


def _closes(bars: list[dict[str, Any]], symbol: str) -> list[Decimal] | None:
    points: list[tuple[date, Decimal]] = []
    seen: set[date] = set()
    for item in bars:
        if item.get("symbol") not in (None, symbol):
            return None
        try:
            session = date.fromisoformat(str(item["session_date"]))
            close = Decimal(str(item["close"]))
        except (KeyError, ValueError, ArithmeticError):
            return None
        if session in seen or not close.is_finite() or close <= 0:
            return None
        seen.add(session)
        points.append((session, close))
    points.sort(key=lambda row: row[0])
    return [close for _, close in points]


def _num(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"
