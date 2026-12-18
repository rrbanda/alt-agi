"""Polymarket macro odds (FOMC decision, CPI release) — LOG-ONLY event-risk context.

What: implied probabilities from Polymarket prediction markets for the session's FOMC
decision and CPI release, stored inside the EventCalendar record with the time they
were retrieved. Polymarket's public API keeps no history we can query point-in-time,
so the only honest record is our own snapshot at retrieval time.

How: the keyless Polymarket gamma API (``GET /markets?slug=<slug>``), queried ONLY for
FIXED, operator-configured market slugs (``ALT_AGI_POLYMARKET_MARKETS``; empty by
default = disabled). No free-text search: a search would pick whatever market matches
best today, which is neither reproducible nor reviewable.

Validation: outcomes and outcomePrices must be equal-length lists, every price a finite
number in [0, 1]; a malformed market is dropped and reported as a typed ``invalid``
data error, never stored.

Use: none. No decision reads these odds (not eligibility, ranking or the worker); they
are logged until enough history exists to evaluate them offline as an experiment.
"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import date
from typing import Any, cast
from collections.abc import Callable

from alt_agi.adapters.data_errors import data_error
from alt_agi.adapters.public_http import FetchResult, fetch

logger = logging.getLogger(__name__)

GAMMA_MARKETS_URL = "https://gamma-api.polymarket.com/markets"
SOURCE = "polymarket gamma api"
SUPPORTED_EVENT_TYPES = frozenset({"FOMC_DECISION", "CPI"})
MAX_RESPONSE_CHARS = 1_000_000
MAX_CONFIGURED = 50
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,199}$")
_ABSENCE = "prediction-market odds (and odds are not used by any decision)"


def parse_config(raw: str | list | None) -> tuple[list[dict[str, str]], list[str]]:
    """``[{"event_type": "FOMC_DECISION", "date": "2026-12-16", "slug": "..."}]`` → (entries, problems)."""
    if not raw:
        return [], []
    try:
        items = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return [], ["POLYMARKET_CONFIG_INVALID: ALT_AGI_POLYMARKET_MARKETS is not JSON"]
    if not isinstance(items, list):
        return [], ["POLYMARKET_CONFIG_INVALID: expected a JSON list"]
    entries, problems = [], []
    for i, item in enumerate(items[:MAX_CONFIGURED]):
        if not isinstance(item, dict):
            problems.append(f"POLYMARKET_CONFIG_INVALID: entry {i} is not an object")
            continue
        et, day, slug = item.get("event_type"), item.get("date"), item.get("slug")
        try:
            date.fromisoformat(str(day))
        except ValueError:
            problems.append(f"POLYMARKET_CONFIG_INVALID: entry {i} date {day!r}")
            continue
        if et not in SUPPORTED_EVENT_TYPES:
            problems.append(
                f"POLYMARKET_CONFIG_INVALID: entry {i} event_type {et!r} (supported: {sorted(SUPPORTED_EVENT_TYPES)})"
            )
            continue
        if not isinstance(slug, str) or not _SLUG.match(slug):
            problems.append(f"POLYMARKET_CONFIG_INVALID: entry {i} slug {slug!r}")
            continue
        entries.append({"event_type": et, "date": str(day), "slug": slug})
    return entries, problems


def _as_list(value: Any) -> list | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, list) else None


def parse_market(payload: Any, slug: str) -> tuple[dict[str, Any] | None, str | None]:
    """The configured market from a gamma ``/markets`` answer → (market, problem)."""
    markets = payload if isinstance(payload, list) else [payload] if isinstance(payload, dict) else None
    if markets is None:
        return None, "answer is not a market list"
    market = next((m for m in markets if isinstance(m, dict) and m.get("slug") == slug), None)
    if market is None:
        return None, "no market with the configured slug"
    outcomes = _as_list(market.get("outcomes"))
    prices = _as_list(market.get("outcomePrices"))
    if not outcomes or prices is None or len(outcomes) != len(prices):
        return None, "outcomes / outcomePrices missing or of different length"
    parsed: list[dict[str, Any]] = []
    for name, raw in zip(outcomes, prices, strict=False):
        try:
            price = float(raw)
        except (TypeError, ValueError):
            return None, f"price {raw!r} is not a number"
        if not isinstance(name, str) or not name or not math.isfinite(price) or not 0.0 <= price <= 1.0:
            return None, f"outcome {name!r} has price {raw!r} outside [0, 1]"
        parsed.append({"name": name[:200], "price": price})
    question = market.get("question")
    if not isinstance(question, str) or not question:
        return None, "market has no question"
    volume = market.get("volumeNum", market.get("volume"))
    try:
        volume = float(volume) if volume is not None else None
        volume = volume if volume is not None and math.isfinite(volume) else None
    except (TypeError, ValueError):
        volume = None
    return {
        "market_slug": slug,
        "market_id": str(market["id"]) if market.get("id") is not None else None,
        "question": question[:500],
        "outcomes": parsed,
        "closed": market.get("closed") if isinstance(market.get("closed"), bool) else None,
        "end_date": market.get("endDate") if isinstance(market.get("endDate"), str) else None,
        "volume": volume,
    }, None


def _fetch_slug(slug: str) -> FetchResult:
    return fetch("polymarket", GAMMA_MARKETS_URL, params={"slug": slug})


def odds_for_session(
    session_date: str, configured: list[dict[str, str]], fetcher: Callable[[str], FetchResult] = _fetch_slug
) -> dict[str, Any]:
    """Odds snapshots for the configured markets of ``session_date`` (never raises)."""
    out: dict[str, Any] = {"odds": [], "sources": [], "limitations": [], "data_errors": []}
    for entry in (e for e in configured if e["date"] == session_date):
        slug = entry["slug"]
        res = fetcher(slug)
        url = f"{GAMMA_MARKETS_URL}?slug={slug}"
        name = f"polymarket {entry['event_type']} {slug} (log-only)"
        retrieved = res.retrieved_at.isoformat()
        err: dict[str, Any] | None = None
        market = None
        if not res.ok:
            err = res.data_error("polymarket", absence=_ABSENCE)
        elif len(res.text) > MAX_RESPONSE_CHARS:
            err = data_error(
                "polymarket", "invalid", f"answer for {slug} exceeds {MAX_RESPONSE_CHARS} chars", absence=_ABSENCE
            )
        else:
            try:
                market, problem = parse_market(res.json(), slug)
            except ValueError:
                market, problem = None, "answer is not JSON"
            if market is None:
                err = data_error("polymarket", "invalid", f"market {slug} dropped: {problem}", absence=_ABSENCE)
        if err is not None:
            out["data_errors"].append(err)
            out["limitations"].append(err["message"])
            out["sources"].append(
                {"name": name, "url": url, "available": False, "retrieved_at": retrieved, "error": err["kind"]}
            )
            continue
        out["sources"].append({"name": name, "url": url, "available": True, "retrieved_at": retrieved, "error": None})
        out["odds"].append(
            {
                "event_type": entry["event_type"],
                **cast("dict[str, Any]", market),  # err is None, so parse_market returned a market
                "source": SOURCE,
                "source_url": url,
                "retrieved_at": retrieved,
                "log_only": True,
            }
        )
    return out


def configured_markets() -> tuple[list[dict[str, str]], list[str]]:
    from alt_agi.config import settings  # noqa: PLC0415

    return parse_config(getattr(settings, "POLYMARKET_MARKETS", ""))
