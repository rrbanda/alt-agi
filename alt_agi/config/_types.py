"""Reusable validated setting types.

Each validator accepts exactly the values the code consuming the setting already handled
and rejects at startup what used to fail later (or silently). Values are returned in the
form the call sites have always received (plain ``str``), normalised only where the
consumer is indifferent to the normalisation (``9:5`` → ``09:05``).
"""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import AfterValidator, SecretStr

# Characters that can never be part of a principal / item name in a comma list; seeing one
# means the value was mis-quoted (e.g. a JSON list where a comma list is expected).
_BAD_ITEM = re.compile(r"[\s\"'\[\]{}=]")
_HOURS = 24
_MINUTES = 60


_EXPECT_HHMM = "must be HH:MM (24h, US/Eastern)"
_EXPECT_NAMES = "must be a comma-separated list of names"
_EXPECT_ORIGINS = "must be '*' or a comma list of http(s)://host[:port] origins"
_EXPECT_URL = "must be an absolute http(s):// URL or empty"
_EXPECT_DATE = "must be YYYY-MM-DD or empty"


class SettingValueError(ValueError):
    """A setting value outside its accepted form (pydantic reports it with the field name)."""

    def __init__(self, expected: str, got: object) -> None:
        super().__init__(f"{expected}, got {got!r}")


class BlackoutRangeError(ValueError):
    def __init__(self, got: str) -> None:
        super().__init__(f"COPILOT_BLACKOUT_ET {got!r} must be 'HH:MM-HH:MM' (start before end) or empty")


def _parse_hhmm(text: str) -> tuple[int, int] | None:
    hh, sep, mm = text.strip().partition(":")
    if not (sep and hh.isdigit() and mm.isdigit()):
        return None
    h, m = int(hh), int(mm)
    return (h, m) if h < _HOURS and m < _MINUTES else None


def _items(v: str | None) -> list[str]:
    return [item.strip() for item in (v or "").split(",") if item.strip()]


def csv_set(v: str | None) -> frozenset[str]:
    """The names of a comma list (blank items dropped) — the one parser for every
    ``*_PRINCIPALS`` / ``*_PRODUCERS`` setting."""
    return frozenset(_items(v))


def hh_mm(v: str) -> str:
    """``HH:MM`` (24h, US/Eastern), normalised to two digits each."""
    t = _parse_hhmm(v or "")
    if t is None:
        raise SettingValueError(_EXPECT_HHMM, v)
    return f"{t[0]:02d}:{t[1]:02d}"


def hh_mm_range(v: str) -> str:
    """``HH:MM-HH:MM`` with start before end, or empty (disabled)."""
    v = (v or "").strip()
    if not v:
        return ""
    start, _, end = v.partition("-")
    a, b = _parse_hhmm(start), _parse_hhmm(end)
    if a is None or b is None or a >= b:
        raise BlackoutRangeError(v)
    return f"{a[0]:02d}:{a[1]:02d}-{b[0]:02d}:{b[1]:02d}"


def csv_items(v: str) -> str:
    """A comma list of names. Blank items are ignored by every consumer; an item containing
    whitespace, quotes, brackets or ``=`` is a mis-quoted value and is rejected. The raw
    string is returned unchanged (consumers split it themselves)."""
    for item in _items(v):
        if _BAD_ITEM.search(item):
            raise SettingValueError(_EXPECT_NAMES, item)
    return v


def csv_origins(v: str) -> str:
    """CORS origins: empty, ``*`` or a comma list of ``scheme://host[:port]`` origins."""
    for item in _items(v):
        if item == "*":
            continue
        parts = urlsplit(item)
        if parts.scheme not in ("http", "https") or not parts.netloc or _BAD_ITEM.search(item):
            raise SettingValueError(_EXPECT_ORIGINS, item)
    return v


def optional_url(v: str) -> str:
    """Empty (feature off) or an absolute ``http(s)://host…`` URL."""
    s = (v or "").strip()
    if s:
        parts = urlsplit(s)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise SettingValueError(_EXPECT_URL, v)
    return v


def optional_date(v: str) -> str:
    """Empty or ``YYYY-MM-DD``."""
    s = (v or "").strip()
    if s:
        try:
            date.fromisoformat(s)
        except ValueError:
            raise SettingValueError(_EXPECT_DATE, v) from None
    return v


HHMM = Annotated[str, AfterValidator(hh_mm)]
HHMMRange = Annotated[str, AfterValidator(hh_mm_range)]
CsvNames = Annotated[str, AfterValidator(csv_items)]
CsvOrigins = Annotated[str, AfterValidator(csv_origins)]
OptionalUrl = Annotated[str, AfterValidator(optional_url)]
OptionalDate = Annotated[str, AfterValidator(optional_date)]


def secret_value(v: SecretStr | str | None) -> str:
    """Plain value of a secret setting (accepts a raw ``str`` for callers holding one)."""
    if v is None:
        return ""
    return v.get_secret_value() if isinstance(v, SecretStr) else v
