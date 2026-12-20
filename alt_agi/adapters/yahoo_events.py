"""Yahoo Finance (yfinance) per-symbol event data — fallback/secondary source.

- ``earnings_timing(symbol, day)``: ``Ticker.get_earnings_dates()`` returns report
  timestamps in America/New_York; the hour gives the timing (before 09:30 → BMO,
  at/after 16:00 → AMC, in between → DURING_MARKET). Midnight timestamps mean
  "time not known" → UNKNOWN. Used only for scan symbols missing from the Nasdaq
  earnings calendar. Cached 1 hour.
- ``recent_actions(symbol)``: last ~2 months of splits/dividends from
  ``Ticker.history(period="2mo", actions=True)`` (bounded download, explicit
  timeout) — catches splits that already went ex and still distort ATR/RVOL.
  Cached 6 hours.

All calls are failure-tolerant: errors come back as ``available=False`` with an
``error`` string and are counted under provider ``yfinance_events``.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any

from alt_agi import observability
from alt_agi.adapters.public_http import TTLCache, now_utc
from alt_agi.market_calendar import ET

logger = logging.getLogger(__name__)

_EARN_CACHE = TTLCache(ttl=3600.0, fail_ttl=600.0)
_ACTION_CACHE = TTLCache(ttl=6 * 3600.0, fail_ttl=600.0)
SOURCE = "yfinance"
SOURCE_URL = "https://finance.yahoo.com"


def _timeout() -> float:
    from alt_agi.config import settings  # noqa: PLC0415

    return float(settings.YAHOO_TIMEOUT_SECONDS)


def timing_from_timestamp(ts: datetime) -> str:
    local = ts.astimezone(ET) if ts.tzinfo else ts.replace(tzinfo=ET)
    hm = (local.hour, local.minute)
    if hm == (0, 0):
        return "UNKNOWN"
    if hm < (9, 30):
        return "BMO"
    if hm >= (16, 0):
        return "AMC"
    return "DURING_MARKET"


def earnings_rows_for_day(timestamps: list[datetime], day: date) -> list[datetime]:
    return [t for t in timestamps if (t.astimezone(ET) if t.tzinfo else t).date() == day]


def earnings_timing(symbol: str, day: date | str) -> dict[str, Any]:
    d = date.fromisoformat(day) if isinstance(day, str) else day

    def _load() -> dict[str, Any]:
        retrieved_at = now_utc().isoformat()
        try:
            import yfinance as yf  # noqa: PLC0415

            df = yf.Ticker(symbol).get_earnings_dates(limit=8)
            stamps = [] if df is None or df.empty else [t.to_pydatetime() for t in df.index]
        except Exception as exc:
            observability.record_provider_call("yfinance_events", ok=False)
            return {
                "available": False,
                "symbol": symbol,
                "retrieved_at": retrieved_at,
                "error": f"YFINANCE_EARNINGS_ERROR: {type(exc).__name__}: {str(exc)[:80]}",
            }
        observability.record_provider_call("yfinance_events", ok=True)
        hits = earnings_rows_for_day(stamps, d)
        return {
            "available": True,
            "symbol": symbol,
            "retrieved_at": retrieved_at,
            "error": None,
            "reports_on_day": bool(hits),
            "timing": timing_from_timestamp(hits[0]) if hits else None,
        }

    return _EARN_CACHE.get_or_load(f"{symbol}:{d.isoformat()}", _load)


def actions_from_frame(df: Any) -> list[dict[str, Any]]:
    """Rows of a yfinance history(actions=True) frame with a split or dividend."""
    out: list[dict[str, Any]] = []
    if df is None or getattr(df, "empty", True):
        return out
    for ts, row in df.iterrows():
        ex = (ts.tz_convert(ET) if getattr(ts, "tzinfo", None) else ts).date().isoformat()
        split = float(row.get("Stock Splits", 0) or 0)
        div = float(row.get("Dividends", 0) or 0)
        if split:
            out.append(
                {
                    "action_type": "REVERSE_SPLIT" if split < 1 else "SPLIT",
                    "ex_date": ex,
                    "ratio": f"{split:g}:1" if split >= 1 else f"1:{1 / split:g}",
                    "value": split,
                }
            )
        if div:
            out.append({"action_type": "DIVIDEND", "ex_date": ex, "ratio": None, "value": round(div, 6)})
    return out


def recent_actions(symbol: str) -> dict[str, Any]:
    def _load() -> dict[str, Any]:
        retrieved_at = now_utc().isoformat()
        try:
            import yfinance as yf  # noqa: PLC0415

            df = yf.Ticker(symbol).history(period="2mo", actions=True, auto_adjust=False, timeout=_timeout())
        except Exception as exc:
            observability.record_provider_call("yfinance_events", ok=False)
            return {
                "available": False,
                "symbol": symbol,
                "actions": [],
                "retrieved_at": retrieved_at,
                "error": f"YFINANCE_ACTIONS_ERROR: {type(exc).__name__}: {str(exc)[:80]}",
            }
        observability.record_provider_call("yfinance_events", ok=True)
        return {
            "available": True,
            "symbol": symbol,
            "actions": actions_from_frame(df),
            "retrieved_at": retrieved_at,
            "error": None,
        }

    return _ACTION_CACHE.get_or_load(symbol, _load)


_DATES_CACHE = TTLCache(ttl=6 * 3600.0, fail_ttl=600.0)


def earnings_dates(symbol: str) -> dict[str, Any]:
    """Past and scheduled earnings report dates (US/Eastern) for ``symbol`` — the profile check
    takes the next one on or after its session. Cached 6 hours; failures are ``available=False``."""

    def _load() -> dict[str, Any]:
        retrieved_at = now_utc().isoformat()
        try:
            import yfinance as yf  # noqa: PLC0415

            df = yf.Ticker(symbol).get_earnings_dates(limit=12)
            stamps = [] if df is None or df.empty else [t.to_pydatetime() for t in df.index]
        except Exception as exc:  # noqa: BLE001 — any provider failure is a data gap, never "no earnings"
            observability.record_provider_call("yfinance_events", ok=False)
            return {
                "available": False,
                "symbol": symbol,
                "dates": [],
                "retrieved_at": retrieved_at,
                "error": f"YFINANCE_EARNINGS_ERROR: {type(exc).__name__}: {str(exc)[:80]}",
            }
        observability.record_provider_call("yfinance_events", ok=True)
        days = sorted({(s.astimezone(ET) if s.tzinfo else s).date().isoformat() for s in stamps})
        return {"available": True, "symbol": symbol, "dates": days, "retrieved_at": retrieved_at, "error": None}

    return _DATES_CACHE.get_or_load(symbol, _load)


def dividends_1y(symbol: str) -> dict[str, Any]:
    """Cash dividends (ex-date, amount per share) over the trailing year. Cached 6 hours."""

    def _load() -> dict[str, Any]:
        retrieved_at = now_utc().isoformat()
        try:
            import yfinance as yf  # noqa: PLC0415

            df = yf.Ticker(symbol).history(period="1y", actions=True, auto_adjust=False, timeout=_timeout())
        except Exception as exc:  # noqa: BLE001 — a provider failure is a data gap, never "no dividends"
            observability.record_provider_call("yfinance_events", ok=False)
            return {
                "available": False,
                "symbol": symbol,
                "dividends": [],
                "retrieved_at": retrieved_at,
                "error": f"YFINANCE_ACTIONS_ERROR: {type(exc).__name__}: {str(exc)[:80]}",
            }
        observability.record_provider_call("yfinance_events", ok=True)
        rows = [r for r in actions_from_frame(df) if r["action_type"] == "DIVIDEND"]
        return {
            "available": True,
            "symbol": symbol,
            "retrieved_at": retrieved_at,
            "error": None,
            "dividends": [{"ex_date": r["ex_date"], "amount": r["value"]} for r in rows],
        }

    return _DATES_CACHE.get_or_load(f"div:{symbol}", _load)
