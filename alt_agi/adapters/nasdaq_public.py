"""Nasdaq public feeds — earnings calendar, stock-split calendar, trade halts.

No API key. Endpoints (checked 2026-12):

- Earnings: ``https://api.nasdaq.com/api/calendar/earnings?date=YYYY-MM-DD``
  JSON ``data.rows[]`` with ``symbol`` and ``time`` ∈ {``time-pre-market``,
  ``time-after-hours``, ``time-not-supplied``} → BMO / AMC / UNKNOWN. One call
  per date covers every reporting company, so it is the primary earnings-timing
  source (yfinance is the per-symbol fallback). Cached 1 hour.
- Splits: ``https://api.nasdaq.com/api/calendar/splits`` JSON ``data.rows[]``
  with ``symbol``, ``ratio`` ("1 : 30", "1:50", "10 : 1", "2%") and
  ``executionDate`` (MM/DD/YYYY) — upcoming splits. Cached 6 hours.
- Trade halts: ``https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts`` RSS 2.0
  with ``ndaq:`` elements (IssueSymbol, HaltDate, HaltTime, ReasonCode,
  ResumptionDate, ResumptionTradeTime; times are US/Eastern). An item with no
  ResumptionTradeTime is a halt still in force. Cached 60 seconds.

Parsers are pure functions over the payload (tested on recorded fixtures).
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime
from typing import Any

from alt_agi.adapters.public_http import TTLCache, fetch
from alt_agi.market_calendar import ET

logger = logging.getLogger(__name__)

EARNINGS_URL = "https://api.nasdaq.com/api/calendar/earnings"
SPLITS_URL = "https://api.nasdaq.com/api/calendar/splits"
HALTS_URL = "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts"

_EARN_CACHE = TTLCache(ttl=3600.0, fail_ttl=300.0)
_SPLIT_CACHE = TTLCache(ttl=6 * 3600.0, fail_ttl=600.0)
_HALT_CACHE = TTLCache(ttl=60.0, fail_ttl=60.0)

_JSON_HEADERS = {"Accept": "application/json, text/plain, */*"}

_TIMING = {"time-pre-market": "BMO", "time-after-hours": "AMC", "time-not-supplied": "UNKNOWN"}


def _norm_symbol(sym: str) -> str:
    return (sym or "").strip().upper().replace("/", ".")


def parse_earnings(data: Any) -> dict[str, dict[str, Any]]:
    """symbol → {timing, fiscal_quarter, eps_forecast, name}."""
    rows = (((data or {}).get("data") or {}).get("rows")) or []
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        sym = _norm_symbol(r.get("symbol", ""))
        if not sym:
            continue
        out[sym] = {
            "timing": _TIMING.get((r.get("time") or "").strip(), "UNKNOWN"),
            "fiscal_quarter": (r.get("fiscalQuarterEnding") or None),
            "eps_forecast": (r.get("epsForecast") or None),
            "name": r.get("name"),
        }
    return out


def parse_splits(data: Any) -> list[dict[str, Any]]:
    rows = (((data or {}).get("data") or {}).get("rows")) or []
    out = []
    for r in rows:
        sym = _norm_symbol(r.get("symbol", ""))
        try:
            ex = datetime.strptime((r.get("executionDate") or "").strip(), "%m/%d/%Y").date()
        except ValueError:
            continue
        ratio = (r.get("ratio") or "").strip()
        out.append({"symbol": sym, "ex_date": ex.isoformat(), "ratio": ratio, "reverse": _is_reverse_ratio(ratio)})
    return out


def _is_reverse_ratio(ratio: str) -> bool | None:
    """Nasdaq ratios are "new : old" — "1 : 30" is a 1-for-30 reverse split."""
    m = re.match(r"\s*([\d.]+)\s*:\s*([\d.]+)\s*$", ratio)
    if not m:
        return None  # e.g. "2%" stock dividend
    new, old = float(m.group(1)), float(m.group(2))
    return new < old


def _tag(item: str, name: str) -> str:
    m = re.search(rf"<ndaq:{name}>(.*?)</ndaq:{name}>", item, re.S)
    return m.group(1).strip() if m else ""


def _et(d: str, t: str) -> datetime | None:
    if not d or not t:
        return None
    try:
        return datetime.strptime(f"{d.strip()} {t.strip()[:8]}", "%m/%d/%Y %H:%M:%S").replace(tzinfo=ET)
    except ValueError:
        return None


def parse_halts(xml_text: str) -> list[dict[str, Any]]:
    out = []
    for item in re.findall(r"<item>(.*?)</item>", xml_text, re.S):
        sym = _norm_symbol(_tag(item, "IssueSymbol"))
        if not sym:
            continue
        halted_at = _et(_tag(item, "HaltDate"), _tag(item, "HaltTime"))
        resumed_at = _et(_tag(item, "ResumptionDate"), _tag(item, "ResumptionTradeTime"))
        out.append(
            {
                "symbol": sym,
                "market": _tag(item, "Market") or None,
                "reason_code": _tag(item, "ReasonCode") or None,
                "halted_at": halted_at.isoformat() if halted_at else None,
                "resumption_trade_at": resumed_at.isoformat() if resumed_at else None,
            }
        )
    return out


def halt_status(halts: list[dict[str, Any]], symbol: str, now: datetime) -> dict[str, Any]:
    """Status of ``symbol`` at ``now``: HALTED, RESUMED_TODAY or NOT_HALTED."""
    mine = [h for h in halts if h["symbol"] == symbol and h.get("halted_at")]
    if not mine:
        return {"status": "NOT_HALTED", "reason_code": None, "halted_at": None, "resumption_trade_at": None}
    latest = max(mine, key=lambda h: h["halted_at"])
    resume = latest.get("resumption_trade_at")
    today = now.astimezone(ET).date()

    def _day(iso: str) -> date:
        return datetime.fromisoformat(iso).astimezone(ET).date()

    if resume is None or datetime.fromisoformat(resume) > now:
        status = "HALTED"
    elif _day(latest["halted_at"]) == today or _day(resume) == today:
        status = "RESUMED_TODAY"
    else:
        status = "NOT_HALTED"
    return {
        "status": status,
        "reason_code": latest.get("reason_code"),
        "halted_at": latest["halted_at"],
        "resumption_trade_at": resume,
        "halts_today": sum(1 for h in mine if _day(h["halted_at"]) == today),
    }


# ── Fetchers ──────────────────────────────────────────────────────────────────


def fetch_earnings(day: date | str) -> dict[str, Any]:
    d = day if isinstance(day, str) else day.isoformat()

    def _load() -> dict[str, Any]:
        res = fetch("nasdaq_earnings", EARNINGS_URL, params={"date": d}, headers=_JSON_HEADERS)
        base = {"date": d, "retrieved_at": res.retrieved_at.isoformat(), "source_url": f"{EARNINGS_URL}?date={d}"}
        if not res.ok:
            return {**base, "available": False, "by_symbol": {}, "error": f"NASDAQ_EARNINGS_UNAVAILABLE: {res.error}"}
        try:
            return {**base, "available": True, "by_symbol": parse_earnings(res.json()), "error": None}
        except Exception as exc:
            return {
                **base,
                "available": False,
                "by_symbol": {},
                "error": f"NASDAQ_EARNINGS_PARSE_ERROR: {type(exc).__name__}",
            }

    return _EARN_CACHE.get_or_load(d, _load)


def fetch_splits() -> dict[str, Any]:
    def _load() -> dict[str, Any]:
        res = fetch("nasdaq_splits", SPLITS_URL, headers=_JSON_HEADERS)
        base = {"retrieved_at": res.retrieved_at.isoformat(), "source_url": SPLITS_URL}
        if not res.ok:
            return {**base, "available": False, "splits": [], "error": f"NASDAQ_SPLITS_UNAVAILABLE: {res.error}"}
        try:
            return {**base, "available": True, "splits": parse_splits(res.json()), "error": None}
        except Exception as exc:
            return {
                **base,
                "available": False,
                "splits": [],
                "error": f"NASDAQ_SPLITS_PARSE_ERROR: {type(exc).__name__}",
            }

    return _SPLIT_CACHE.get_or_load("splits", _load)


def fetch_halts() -> dict[str, Any]:
    def _load() -> dict[str, Any]:
        res = fetch("nasdaq_halts", HALTS_URL, headers={"Accept": "application/rss+xml, text/xml"})
        base = {"retrieved_at": res.retrieved_at.isoformat(), "source_url": HALTS_URL}
        if not res.ok:
            return {**base, "available": False, "halts": [], "error": f"NASDAQ_HALTS_UNAVAILABLE: {res.error}"}
        if "<rss" not in res.text[:500]:
            return {**base, "available": False, "halts": [], "error": "NASDAQ_HALTS_PARSE_ERROR: not an RSS document"}
        return {**base, "available": True, "halts": parse_halts(res.text), "error": None}

    return _HALT_CACHE.get_or_load("halts", _load)
