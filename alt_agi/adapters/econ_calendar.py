"""Macro release calendar adapter — authoritative public schedules only.

Sources (all free, no API key; checked 2026-12):

- Federal Reserve
  * https://www.federalreserve.gov/json/calendar.json — the Board's own events
    feed (type "FOMC": "FOMC Meeting" = statement day, "FOMC Minutes",
    "FOMC Press Conference", with ET times). Covers the current calendar year.
  * https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm — official
    FOMC meeting schedule; covers the current AND next year, so it is used for
    decision dates the JSON feed does not reach yet (statement at 2:00 pm ET).
- BLS — https://www.bls.gov/schedule/news_release/bls.ics (CPI, PPI, Employment
  Situation). BLS rejects anonymous scripted clients (HTTP 403); its policy asks
  automated clients to send a User-Agent with contact details. Set
  ``ALT_AGI_BLS_USER_AGENT`` (falls back to ``ALT_AGI_SEC_EDGAR_USER_AGENT``);
  when neither is set the BLS source is skipped and reported as a limitation.
- BEA — https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics
  (GDP, Personal Income and Outlays / PCE).
- Census — https://www.census.gov/economic-indicators/calendar-listview.html
  (Advance Monthly Retail Sales; the page lists the current schedule year).

Every event carries ``source``, ``source_url`` and ``retrieved_at`` so the
resulting EventCalendar is point-in-time: it states what was known when.
Parsers are pure functions over the raw payload so tests can run on recorded
fixtures without network access.
"""

from __future__ import annotations

import html as _html
import logging
import re
from datetime import date, datetime, timezone
from typing import Any

from alt_agi.adapters.data_errors import data_error
from alt_agi.adapters.public_http import TTLCache, fetch, now_utc
from alt_agi.market_calendar import ET

logger = logging.getLogger(__name__)

FED_JSON_URL = "https://www.federalreserve.gov/json/calendar.json"
FED_HTML_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
BLS_ICS_URL = "https://www.bls.gov/schedule/news_release/bls.ics"
BEA_ICS_URL = "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics"
CENSUS_URL = "https://www.census.gov/economic-indicators/calendar-listview.html"

_CACHE = TTLCache(ttl=12 * 3600.0, fail_ttl=900.0)
_ABSENCE = "scheduled macro events"

_MONTHS = {
    m: i
    for i, m in enumerate(
        [
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ],
        start=1,
    )
}
_MONTH_ABBR = {k[:3]: v for k, v in _MONTHS.items()}


def _event(
    event_type: str,
    title: str,
    when: datetime,
    importance: str,
    source: str,
    source_url: str,
    retrieved_at: datetime,
) -> dict[str, Any]:
    local = when.astimezone(ET)
    return {
        "event_type": event_type,
        "title": title,
        "date": local.date().isoformat(),
        "time_et": local.strftime("%H:%M"),
        "scheduled_at": local.astimezone(timezone.utc).isoformat(),
        "importance": importance,
        "source": source,
        "source_url": source_url,
        "retrieved_at": retrieved_at.isoformat(),
    }


def _parse_clock(text: str) -> tuple[int, int] | None:
    """'2:00 p.m.' / '8:30 AM' → (14, 0) / (8, 30)."""
    m = re.match(r"\s*(\d{1,2}):(\d{2})\s*([ap])\.?\s*m\.?", text or "", re.I)
    if not m:
        return None
    hh, mm = int(m.group(1)) % 12, int(m.group(2))
    if m.group(3).lower() == "p":
        hh += 12
    return hh, mm


# ── Federal Reserve ───────────────────────────────────────────────────────────

_FED_TITLES = {
    "fomc meeting": ("FOMC_DECISION", "HIGH"),
    "fomc minutes": ("FOMC_MINUTES", "MEDIUM"),
    "fomc press conference": ("FOMC_PRESS_CONFERENCE", "HIGH"),
}


def parse_fed_calendar_json(data: Any, retrieved_at: datetime) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    rows = data.get("events", []) if isinstance(data, dict) else []
    for row in rows:
        if not isinstance(row, dict) or (row.get("type") or "").strip() != "FOMC":
            continue
        kind = _FED_TITLES.get((row.get("title") or "").strip().lower())
        if kind is None:
            continue
        try:
            year, month = (int(x) for x in str(row.get("month", "")).split("-", 1))
            day = int(str(row.get("days", "")).split("-")[-1])
        except ValueError:
            continue
        clock = _parse_clock(row.get("time") or "") or (14, 0)
        when = datetime(year, month, day, clock[0], clock[1], tzinfo=ET)
        title = (row.get("title") or "").strip()
        desc = re.sub(r"<[^>]+>", " ", _html.unescape(_html.unescape(row.get("description") or "")))
        desc = " ".join(desc.split())
        if desc and kind[0] != "FOMC_PRESS_CONFERENCE":
            title = f"{title} ({desc})"
        events.append(
            _event(kind[0], title, when, kind[1], "federalreserve.gov calendar.json", FED_JSON_URL, retrieved_at)
        )
    return events


def parse_fomc_meetings_html(text: str, retrieved_at: datetime) -> list[dict[str, Any]]:
    """Statement (decision) days from the official FOMC meeting calendar page."""
    events: list[dict[str, Any]] = []
    headers = list(re.finditer(r"(\d{4}) FOMC Meetings", text))
    for idx, hdr in enumerate(headers):
        year = int(hdr.group(1))
        segment = text[hdr.end() : headers[idx + 1].start() if idx + 1 < len(headers) else len(text)]
        for m in re.finditer(
            r"fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?"
            r"fomc-meeting__date[^>]*>([^<]+)</div>",
            segment,
            re.S,
        ):
            month_label, day_label = m.group(1).strip(), m.group(2).strip()
            if "notation" in day_label.lower():
                continue  # notation votes are not scheduled statement releases
            months = [p.strip().lower() for p in month_label.split("/")]
            month_key = months[-1]
            month = _MONTHS.get(month_key) or _MONTH_ABBR.get(month_key[:3])
            day_m = re.findall(r"\d{1,2}", day_label)
            if not month or not day_m:
                continue
            try:
                when = datetime(year, month, int(day_m[-1]), 14, 0, tzinfo=ET)
            except ValueError:
                continue
            sep = " (SEP)" if "*" in day_label else ""
            events.append(
                _event(
                    "FOMC_DECISION",
                    f"FOMC Meeting {month_label} {day_label.rstrip('*')}{sep}",
                    when,
                    "HIGH",
                    "federalreserve.gov FOMC calendar",
                    FED_HTML_URL,
                    retrieved_at,
                )
            )
    return events


def merge_fed_events(json_events: list[dict], html_events: list[dict]) -> list[dict]:
    """JSON feed wins (explicit times); HTML fills decision days the feed lacks."""
    seen = {(e["event_type"], e["date"]) for e in json_events}
    return json_events + [e for e in html_events if (e["event_type"], e["date"]) not in seen]


# ── iCalendar (BLS, BEA) ──────────────────────────────────────────────────────


def _ics_unescape(v: str) -> str:
    return v.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def parse_ics(text: str) -> list[dict[str, Any]]:
    """Minimal RFC 5545 VEVENT reader → [{summary, start (aware datetime)}]."""
    unfolded: list[str] = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and unfolded:
            unfolded[-1] += raw[1:]
        else:
            unfolded.append(raw)
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in unfolded:
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT":
            if cur and cur.get("summary") and cur.get("start"):
                out.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            name_params, value = line.split(":", 1)
            parts = name_params.split(";")
            name = parts[0].upper()
            params = dict(p.split("=", 1) for p in parts[1:] if "=" in p)
            if name == "SUMMARY":
                cur["summary"] = _ics_unescape(value).strip()
            elif name == "DTSTART":
                cur["start"] = _ics_datetime(value.strip(), params)
    return out


def _ics_datetime(value: str, params: dict[str, str]) -> datetime | None:
    try:
        if params.get("VALUE", "").upper() == "DATE" or len(value) == 8:
            d = datetime.strptime(value[:8], "%Y%m%d")
            return d.replace(hour=8, minute=30, tzinfo=ET)  # date-only: assume 8:30 ET release
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        # TZID=US-Eastern / America/New_York or floating time: treat as ET (all sources are US/ET)
        return datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=ET)
    except ValueError:
        return None


def classify_bls(summary: str) -> tuple[str, str] | None:
    s = summary.lower()
    if s.startswith("consumer price index") or "consumer price index for" in s:
        return "CPI", "HIGH"
    if s.startswith("employment situation"):
        return "EMPLOYMENT_SITUATION", "HIGH"
    if s.startswith("producer price index"):
        return "PPI", "MEDIUM"
    return None


def classify_bea(summary: str) -> tuple[str, str] | None:
    s = summary.lower()
    if "by state" in s and not s.startswith("gdp ("):
        return None
    if s.startswith("gross domestic product") or s.startswith("gdp ("):
        return "GDP", "HIGH" if "advance" in s else "MEDIUM"
    if s.startswith("personal income and outlays"):
        return "PCE", "MEDIUM"
    return None


def ics_events(text: str, classifier, source: str, source_url: str, retrieved_at: datetime) -> list[dict]:
    events = []
    for ev in parse_ics(text):
        kind = classifier(ev["summary"])
        if kind and ev.get("start"):
            events.append(_event(kind[0], ev["summary"], ev["start"], kind[1], source, source_url, retrieved_at))
    return events


# ── Census ────────────────────────────────────────────────────────────────────

_RETAIL_NAME = "advance monthly sales for retail and food services"


def parse_census_calendar(text: str, retrieved_at: datetime) -> list[dict[str, Any]]:
    events = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
        name_m = re.search(r"<a[^>]*>(.*?)</a>", row, re.S)
        key_m = re.search(r'sorttable_customkey="(\d{12})"', row)
        if not name_m or not key_m:
            continue
        name = " ".join(_html.unescape(re.sub(r"<[^>]+>", "", name_m.group(1))).split())
        if name.lower() != _RETAIL_NAME:
            continue
        when = datetime.strptime(key_m.group(1), "%Y%m%d%H%M").replace(tzinfo=ET)
        events.append(
            _event(
                "RETAIL_SALES", name, when, "MEDIUM", "census.gov economic indicator calendar", CENSUS_URL, retrieved_at
            )
        )
    return events


# ── Fetchers (cached) ─────────────────────────────────────────────────────────


def _bls_user_agent() -> str:
    from alt_agi.config import settings  # noqa: PLC0415

    return (getattr(settings, "BLS_USER_AGENT", "") or settings.SEC_EDGAR_USER_AGENT or "").strip()


def _load(provider: str, url: str, parse, headers: dict | None = None) -> dict[str, Any]:
    res = fetch(provider, url, headers=headers)
    if not res.ok:
        return {
            "available": False,
            "events": [],
            "retrieved_at": res.retrieved_at.isoformat(),
            "source_url": url,
            "error": f"{provider.upper()}_UNAVAILABLE: {res.error}",
            "data_errors": [res.data_error(provider, absence=_ABSENCE)],
        }
    try:
        events = parse(res)
    except Exception as exc:
        logger.warning("econ-calendar: %s parse failed: %s", provider, exc)
        return {
            "available": False,
            "events": [],
            "retrieved_at": res.retrieved_at.isoformat(),
            "source_url": url,
            "error": f"{provider.upper()}_PARSE_ERROR: {type(exc).__name__}",
            "data_errors": [
                data_error(provider, "invalid", f"unparseable schedule ({type(exc).__name__})", absence=_ABSENCE)
            ],
        }
    return {
        "available": True,
        "events": events,
        "retrieved_at": res.retrieved_at.isoformat(),
        "source_url": url,
        "error": None,
        "data_errors": [],
    }


def fetch_fed() -> dict[str, Any]:
    js = _CACHE.get_or_load(
        "fed-json",
        lambda: _load("fed_calendar", FED_JSON_URL, lambda r: parse_fed_calendar_json(r.json(), r.retrieved_at)),
    )
    ht = _CACHE.get_or_load(
        "fed-html",
        lambda: _load("fed_fomc_page", FED_HTML_URL, lambda r: parse_fomc_meetings_html(r.text, r.retrieved_at)),
    )
    errors = [x["error"] for x in (js, ht) if x.get("error")]
    return {
        "available": js["available"] or ht["available"],
        "events": merge_fed_events(js["events"], ht["events"]),
        "sources": [
            _source_entry("federalreserve.gov calendar.json", js),
            _source_entry("federalreserve.gov FOMC calendar", ht),
        ],
        "errors": errors,
        "data_errors": [e for x in (js, ht) for e in x.get("data_errors") or []],
    }


def fetch_bls() -> dict[str, Any]:
    ua = _bls_user_agent()
    if not ua:
        res = {
            "available": False,
            "events": [],
            "retrieved_at": now_utc().isoformat(),
            "source_url": BLS_ICS_URL,
            "error": "BLS_SKIPPED: set ALT_AGI_BLS_USER_AGENT (contact UA) — CPI/PPI/NFP dates unavailable",
            "data_errors": [
                data_error(
                    "bls_schedule",
                    "unavailable",
                    "ALT_AGI_BLS_USER_AGENT is not configured",
                    retryable=False,
                    absence="CPI / PPI / employment releases",
                    reason="not_configured",
                )
            ],
        }
    else:
        res = _CACHE.get_or_load(
            "bls",
            lambda: _load(
                "bls_schedule",
                BLS_ICS_URL,
                lambda r: ics_events(r.text, classify_bls, "bls.gov release schedule", BLS_ICS_URL, r.retrieved_at),
                headers={"User-Agent": ua},
            ),
        )
    return {
        **res,
        "sources": [_source_entry("bls.gov release schedule", res)],
        "errors": [res["error"]] if res.get("error") else [],
        "data_errors": list(res.get("data_errors") or []),
    }


def fetch_bea() -> dict[str, Any]:
    res = _CACHE.get_or_load(
        "bea",
        lambda: _load(
            "bea_schedule",
            BEA_ICS_URL,
            lambda r: ics_events(r.text, classify_bea, "bea.gov release schedule", BEA_ICS_URL, r.retrieved_at),
        ),
    )
    return {
        **res,
        "sources": [_source_entry("bea.gov release schedule", res)],
        "errors": [res["error"]] if res.get("error") else [],
        "data_errors": list(res.get("data_errors") or []),
    }


def fetch_census() -> dict[str, Any]:
    res = _CACHE.get_or_load(
        "census", lambda: _load("census_calendar", CENSUS_URL, lambda r: parse_census_calendar(r.text, r.retrieved_at))
    )
    return {
        **res,
        "sources": [_source_entry("census.gov economic indicator calendar", res)],
        "errors": [res["error"]] if res.get("error") else [],
        "data_errors": list(res.get("data_errors") or []),
    }


def _source_entry(name: str, res: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": name,
        "url": res.get("source_url"),
        "available": bool(res.get("available")),
        "retrieved_at": res.get("retrieved_at"),
        "error": res.get("error"),
    }


def fetch_all_macro() -> list[dict[str, Any]]:
    """All macro sources; each result has events/sources/errors. Never raises."""
    out = []
    for fn in (fetch_fed, fetch_bls, fetch_bea, fetch_census):
        try:
            out.append(fn())
        except Exception as exc:  # defensive: a parser bug must not block the calendar
            logger.warning("econ-calendar: %s failed: %s", fn.__name__, exc)
            out.append(
                {
                    "available": False,
                    "events": [],
                    "sources": [],
                    "errors": [f"{fn.__name__.upper()}_ERROR: {type(exc).__name__}"],
                    "data_errors": [
                        data_error(
                            fn.__name__.removeprefix("fetch_"),
                            "invalid",
                            f"adapter failed ({type(exc).__name__})",
                            absence=_ABSENCE,
                        )
                    ],
                }
            )
    return out


def events_on(events: list[dict[str, Any]], session_date: date | str) -> list[dict[str, Any]]:
    d = session_date if isinstance(session_date, str) else session_date.isoformat()
    return [e for e in events if e.get("date") == d]
