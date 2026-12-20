"""Thresholds are the person's: every number in a rule an agent drafts must appear in the person's
own words. Pure functions (no I/O)."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

_NUMBER = re.compile(r"(?<![A-Za-z])\d[\d,]*(?:\.\d+)?")


def _decimal(text: str) -> Decimal | None:
    try:
        value = Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def words_numbers(text: str | None) -> set[Decimal]:
    """Numbers written in ``text`` ("$1,200" → 1200, "20%" → 20, "0.5" → 0.5)."""
    out = set()
    for match in _NUMBER.findall(text or ""):
        value = _decimal(match)
        if value is not None:
            out.add(value.normalize())
    return out


def rule_numbers(value: Any) -> set[Decimal]:
    """Every number inside a rule (nested dicts / lists; numeric strings count; booleans do not)."""
    if isinstance(value, bool) or value is None:
        return set()
    if isinstance(value, int | float | Decimal):
        number = _decimal(str(value))
        return {number.normalize()} if number is not None else set()
    if isinstance(value, str):
        number = _decimal(value) if re.fullmatch(r"-?\d+(?:\.\d+)?", value) else None
        return {abs(number).normalize()} if number is not None else set()
    if isinstance(value, dict):
        return set().union(*(rule_numbers(v) for v in value.values())) if value else set()
    if isinstance(value, list | tuple):
        return set().union(*(rule_numbers(v) for v in value)) if value else set()
    return set()


def unspoken_numbers(rules: list[dict[str, Any]], words: str | None) -> list[str]:
    """Numbers in ``rules`` that the person did not write (sorted, as text); empty = all theirs."""
    said = words_numbers(words)
    return sorted({f"{n:f}" for rule in rules for n in rule_numbers(rule) if n not in said})
