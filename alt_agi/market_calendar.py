"""NYSE trading calendar — US/Eastern session dates and full-day holidays.

Holidays are computed algorithmically (no network, no data files) from the NYSE
holiday rules:

- New Year's Day        Jan 1. Sunday -> Monday Jan 2. Saturday -> NOT observed
                         (NYSE does not close on the preceding Friday, Dec 31).
- Martin Luther King Jr. third Monday of January (since 1998).
- Washington's Birthday  third Monday of February.
- Good Friday            two days before Western Easter (Anonymous Gregorian computus).
- Memorial Day           last Monday of May.
- Juneteenth             June 19 (since 2022). Saturday -> Friday, Sunday -> Monday.
- Independence Day       July 4. Saturday -> Friday, Sunday -> Monday.
- Labor Day              first Monday of September.
- Thanksgiving           fourth Thursday of November.
- Christmas              Dec 25. Saturday -> Friday, Sunday -> Monday.

Unscheduled closures (national days of mourning, weather) cannot be computed and
are listed in ``SPECIAL_CLOSURES``. Early-close half days (1:00 pm ET) are still
trading days and are not modelled here.

"Session date" throughout alt-agi means the US/Eastern calendar date — never the
UTC date. Between 19:00/20:00 ET and midnight ET the UTC date is already the next
day, which previously caused the pipeline and dashboards to look up the wrong day.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
SESSION_DATE_FMT = "%Y-%m-%d"

# Unscheduled full-day closures announced by NYSE.
SPECIAL_CLOSURES: frozenset[date] = frozenset({
    date(2018, 12, 5),   # National Day of Mourning — President George H.W. Bush
    date(2025, 1, 9),    # National Day of Mourning — President Jimmy Carter
})


def easter_sunday(year: int) -> date:
    """Western (Gregorian) Easter Sunday — Anonymous Gregorian algorithm."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """n-th (1-based) given weekday (Mon=0) of a month."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    last = nxt - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    """Saturday -> preceding Friday, Sunday -> following Monday."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=64)
def nyse_holidays(year: int) -> frozenset[date]:
    """All NYSE full-day closures that fall within calendar ``year``."""
    days: set[date] = set()

    new_year = date(year, 1, 1)
    if new_year.weekday() == 6:
        days.add(new_year + timedelta(days=1))
    elif new_year.weekday() != 5:
        days.add(new_year)
    # Saturday Jan 1: not observed (no Dec 31 closure in the prior year either).

    if year >= 1998:
        days.add(_nth_weekday(year, 1, 0, 3))          # MLK Day
    days.add(_nth_weekday(year, 2, 0, 3))              # Washington's Birthday
    days.add(easter_sunday(year) - timedelta(days=2))  # Good Friday
    days.add(_last_weekday(year, 5, 0))                # Memorial Day
    if year >= 2022:
        days.add(_observed(date(year, 6, 19)))         # Juneteenth
    days.add(_observed(date(year, 7, 4)))              # Independence Day
    days.add(_nth_weekday(year, 9, 0, 1))              # Labor Day
    days.add(_nth_weekday(year, 11, 3, 4))             # Thanksgiving
    days.add(_observed(date(year, 12, 25)))            # Christmas

    days.update(d for d in SPECIAL_CLOSURES if d.year == year)
    return frozenset(d for d in days if d.year == year)


def _as_date(d: date | datetime | str) -> date:
    if isinstance(d, datetime):
        if d.tzinfo is not None:
            d = d.astimezone(ET)
        return d.date()
    if isinstance(d, date):
        return d
    return datetime.strptime(d, SESSION_DATE_FMT).date()


def is_holiday(d: date | datetime | str) -> bool:
    dd = _as_date(d)
    return dd in nyse_holidays(dd.year)


def is_trading_day(d: date | datetime | str) -> bool:
    """True when NYSE holds a regular (full or early-close) session on ``d``."""
    dd = _as_date(d)
    return dd.weekday() < 5 and not is_holiday(dd)


def next_trading_day(d: date | datetime | str) -> date:
    """First trading day strictly after ``d``."""
    dd = _as_date(d) + timedelta(days=1)
    while not is_trading_day(dd):
        dd += timedelta(days=1)
    return dd


def previous_trading_day(d: date | datetime | str) -> date:
    """Last trading day strictly before ``d``."""
    dd = _as_date(d) - timedelta(days=1)
    while not is_trading_day(dd):
        dd -= timedelta(days=1)
    return dd


def now_et() -> datetime:
    return datetime.now(timezone.utc).astimezone(ET)


def session_date_et(now: datetime | None = None) -> str:
    """US/Eastern calendar date (YYYY-MM-DD) — the canonical alt-agi session date."""
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("session_date_et requires a timezone-aware datetime")
    return current.astimezone(ET).strftime(SESSION_DATE_FMT)
