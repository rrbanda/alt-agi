"""FOMC economic calendar adapter — Federal Reserve meeting dates.

Fetches FOMC meeting schedule from the public Federal Reserve JSON endpoint.
No API key required. Results cached 24 hours.

CPI/NFP/jobs release dates are not available from a free, programmatic source
without a BLS API key. Consumers needing those dates should check:
  https://www.bls.gov/schedule/news_release/ppi.htm
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone, timedelta
from typing import Any

logger = logging.getLogger(__name__)

_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL = 86400.0  # 24 hours

_FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.json"


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fetch_fomc_sync() -> dict[str, Any]:
    """Fetch FOMC meeting calendar from Federal Reserve public JSON endpoint."""
    try:
        import httpx  # noqa: PLC0415
        resp = httpx.get(_FOMC_URL, timeout=10, follow_redirects=True)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.debug("FOMC calendar fetch failed: %s", exc)
        return {
            "available": False,
            "fomc_meetings": [],
            "limitations": [f"FOMC_FETCH_ERROR: {type(exc).__name__}: {str(exc)[:120]}"],
            "retrieved_at": _now_utc(),
        }

    meetings: list[dict[str, Any]] = []
    # Fed JSON structure: list of year dicts with "year" and "meetings" arrays
    for year_block in data if isinstance(data, list) else []:
        year = year_block.get("year")
        for mtg in year_block.get("meetings", []):
            # Each meeting has: month, day, range (optional), twoDay (optional),
            # presconfind (press conference indicator)
            month = mtg.get("month")
            day = mtg.get("day")
            if not (year and month and day):
                continue
            try:
                # day can be a range like "27-28"; take the last day as the decision day
                day_str = str(day).split("-")[-1].strip()
                meeting_date = datetime(int(year), int(month), int(day_str), tzinfo=timezone.utc)
                meetings.append({
                    "date": meeting_date.strftime("%Y-%m-%d"),
                    "type": "FOMC_MEETING",
                    "press_conference": bool(mtg.get("presconfind") in (True, "true", 1, "1", "Y", "y")),
                    "two_day": bool(mtg.get("twoDay") in (True, "true", 1, "1", "Y", "y")),
                })
            except (ValueError, TypeError):
                continue

    meetings.sort(key=lambda m: m["date"])
    return {
        "available": True,
        "fomc_meetings": meetings,
        "limitations": [],
        "retrieved_at": _now_utc(),
    }


class FredAdapter:
    """Federal Reserve economic calendar adapter.

    Fetches FOMC meeting dates from the public Federal Reserve JSON endpoint.
    No authentication required. Results cached 24 hours.
    """

    async def economic_calendar(self, *, days_ahead: int = 90) -> dict[str, Any]:
        """Return upcoming FOMC meeting dates within the requested window.

        Args:
            days_ahead: Number of days ahead to filter meetings (14–365).

        Returns dict with fomc_meetings list, source_type, and limitations.
        CPI/NFP dates are not included (no free programmatic source available).
        """
        cache_key = "fomc:calendar"
        now = time.monotonic()
        if cache_key in _CACHE:
            ts, cached = _CACHE[cache_key]
            if now - ts < _CACHE_TTL:
                return self._filter_window(cached, days_ahead, int(now - ts))

        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, _fetch_fomc_sync)
        _CACHE[cache_key] = (now, result)
        return self._filter_window(result, days_ahead, 0)

    @staticmethod
    def _filter_window(raw: dict[str, Any], days_ahead: int, cache_age: int) -> dict[str, Any]:
        today = datetime.now(timezone.utc).date()
        cutoff = today + timedelta(days=days_ahead)

        filtered = [
            m for m in raw.get("fomc_meetings", [])
            if today <= datetime.fromisoformat(m["date"]).date() <= cutoff
        ]

        return {
            "source_type": "PUBLIC_OBSERVATION",
            "fomc_meetings": filtered,
            "note": "CPI/NFP/jobs release dates: see https://www.bls.gov/schedule/",
            "limitations": raw.get("limitations", []) + (
                ["CPI and NFP dates not available without BLS API key"]
                if raw.get("available") else []
            ),
            "retrieved_at": raw.get("retrieved_at", _now_utc()),
            "cache_age_seconds": cache_age,
        }
