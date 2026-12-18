"""Event-calendar and eligibility builders (deterministic, no LLM).

Pure-ish functions that assemble the ``EventCalendar`` and
``EligibilityAssessment`` typed outputs from adapter results. Providers are
injectable (``EventProviders``) so tests run on recorded payloads with no
network. ``DeterministicSkillRunner.run_event_calendar`` / ``run_eligibility``
wrap these and publish through the REST API like every other skill.

Design rules:
- Never block: every provider failure becomes a ``limitations`` entry and an
  ``EventSourceStatus(available=False, error=...)``.
- Point-in-time: every event / action carries ``source`` and ``retrieved_at``.
- Prediction-market odds (Polymarket, FOMC/CPI) are LOG-ONLY: recorded in
  ``event_odds`` with ``retrieved_at`` and never read by any flag or decision.
- Long-only ORB framing: an earnings report "affects the session open" when it
  is BMO today or AMC on the previous trading day; AMC today lands after the
  worker is flat (15 min before close).
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from typing import Any
from collections.abc import Callable

from alt_agi.market_calendar import (
    ET,
    is_early_close,
    is_quarterly_expiration_month,
    is_trading_day,
    monthly_opex_date,
    previous_trading_day,
    session_close_et,
)

logger = logging.getLogger(__name__)

COMPUTED_SOURCE = "computed: NYSE calendar rules (alt_agi.market_calendar)"

# Liquidity tiers on average daily dollar volume (close × 10-day avg volume).
LIQUIDITY_TIERS: tuple[tuple[str, float], ...] = (
    ("TIER_1", 500e6),
    ("TIER_2", 100e6),
    ("TIER_3", 20e6),
)
MIN_PRICE = 5.0  # matches the premarket scan / worker price floor
SPLIT_WINDOW_SESSIONS = 2  # a split within ±2 sessions distorts ATR / RVOL baselines
BLOCKING_REASONS = frozenset({"HALTED", "SPLIT_WITHIN_2_SESSIONS", "PRICE_BELOW_MIN", "ILLIQUID"})


def _default_macro() -> list[dict[str, Any]]:
    from alt_agi.adapters.econ_calendar import fetch_all_macro  # noqa: PLC0415

    return fetch_all_macro()


def _default_earnings(day: str) -> dict[str, Any]:
    from alt_agi.adapters.nasdaq_public import fetch_earnings  # noqa: PLC0415

    return fetch_earnings(day)


def _default_yf_timing(symbol: str, day: str) -> dict[str, Any]:
    from alt_agi.adapters.yahoo_events import earnings_timing  # noqa: PLC0415

    return earnings_timing(symbol, day)


def _default_halts() -> dict[str, Any]:
    from alt_agi.adapters.nasdaq_public import fetch_halts  # noqa: PLC0415

    return fetch_halts()


def _default_splits() -> dict[str, Any]:
    from alt_agi.adapters.nasdaq_public import fetch_splits  # noqa: PLC0415

    return fetch_splits()


def _default_odds(session_date: str) -> dict[str, Any]:
    """Polymarket odds for configured FOMC/CPI markets (log-only; disabled when unset)."""
    from alt_agi.adapters.polymarket import configured_markets, odds_for_session  # noqa: PLC0415

    configured, problems = configured_markets()
    out = (
        odds_for_session(session_date, configured)
        if configured
        else {"odds": [], "sources": [], "limitations": [], "data_errors": []}
    )
    out["limitations"] = problems + out["limitations"]
    return out


def _default_actions(symbol: str) -> dict[str, Any]:
    from alt_agi.adapters.yahoo_events import recent_actions  # noqa: PLC0415

    return recent_actions(symbol)


@dataclass
class EventProviders:
    macro: Callable[[], list[dict[str, Any]]] = _default_macro
    earnings: Callable[[str], dict[str, Any]] = _default_earnings
    yf_timing: Callable[[str, str], dict[str, Any]] = _default_yf_timing
    halts: Callable[[], dict[str, Any]] = _default_halts
    splits: Callable[[], dict[str, Any]] = _default_splits
    actions: Callable[[str], dict[str, Any]] = _default_actions
    odds: Callable[[str], dict[str, Any]] = _default_odds
    per_symbol_limit: int = 40
    per_symbol_workers: int = 8
    per_symbol_budget_seconds: float = 20.0
    extra: dict[str, Any] = field(default_factory=dict)


def _bounded_map(fn: Callable[[str], dict], symbols: list[str], providers: EventProviders) -> dict[str, dict]:
    """Run ``fn`` per symbol in a small pool with an overall time budget."""
    out: dict[str, dict] = {}
    if not symbols:
        return out
    pool = ThreadPoolExecutor(max_workers=max(1, providers.per_symbol_workers), thread_name_prefix="evrisk")
    try:
        futs = {s: pool.submit(fn, s) for s in symbols}
        deadline = datetime.now().timestamp() + providers.per_symbol_budget_seconds
        for sym, fut in futs.items():
            try:
                out[sym] = fut.result(timeout=max(deadline - datetime.now().timestamp(), 0.01))
            except FutTimeout:
                out[sym] = {"available": False, "error": "TIMEOUT"}
            except Exception as exc:
                out[sym] = {"available": False, "error": f"{type(exc).__name__}"}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out


def trading_day_offset(session: date, other: date) -> int:
    """Signed number of trading days from ``session`` to ``other`` (0 = same day)."""
    if other == session:
        return 0
    step = 1 if other > session else -1
    n, d = 0, session
    while d != other:
        d += timedelta(days=step)
        if is_trading_day(d):
            n += step
        if abs((d - session).days) > 400:
            break
    # A non-trading ``other`` (weekend ex-date) counts as the next trading day forward.
    if not is_trading_day(other) and step > 0:
        n += 1
    return n


def _source(name: str, url: str | None, available: bool, retrieved_at: str | None, error: str | None) -> dict:
    return {"name": name, "url": url, "available": available, "retrieved_at": retrieved_at, "error": error}


def _session_window(session: date) -> tuple[datetime, datetime | None]:
    open_dt = datetime.combine(session, dtime(9, 30), tzinfo=ET)
    return open_dt, session_close_et(session)


def _with_flags(ev: dict[str, Any], session: date) -> dict[str, Any]:
    open_dt, close_dt = _session_window(session)
    at = datetime.fromisoformat(ev["scheduled_at"]) if ev.get("scheduled_at") else None
    during = bool(at and close_dt and open_dt <= at.astimezone(ET) < close_dt)
    hhmm = (ev.get("time_et") or "allday").replace(":", "")
    return {
        "event_id": f"{ev['event_type']}-{session.isoformat()}-{hhmm}",
        "event_type": ev["event_type"],
        "title": ev["title"],
        "scheduled_at": ev.get("scheduled_at"),
        "time_et": ev.get("time_et"),
        "importance": ev["importance"],
        "during_regular_session": during,
        "source": ev["source"],
        "source_url": ev.get("source_url"),
        "retrieved_at": ev["retrieved_at"],
    }


def computed_events(session: date, now: datetime) -> list[dict[str, Any]]:
    """Early close, monthly/quarterly expiration and index rebalance (no network)."""
    out: list[dict[str, Any]] = []
    close_dt = session_close_et(session)
    if close_dt is None:
        return out
    retrieved = now.isoformat()
    base = {"source": COMPUTED_SOURCE, "source_url": None, "retrieved_at": retrieved}
    close_iso = close_dt.astimezone(ET).isoformat()
    close_hm = close_dt.strftime("%H:%M")
    if is_early_close(session):
        out.append(
            {
                **base,
                "event_type": "EARLY_CLOSE",
                "importance": "HIGH",
                "title": f"NYSE early close {close_hm} ET",
                "scheduled_at": close_iso,
                "time_et": close_hm,
            }
        )
    if monthly_opex_date(session.year, session.month) == session:
        if is_quarterly_expiration_month(session.month):
            out.append(
                {
                    **base,
                    "event_type": "QUARTERLY_OPEX",
                    "importance": "HIGH",
                    "title": "Quarterly options/futures expiration (triple witching)",
                    "scheduled_at": close_iso,
                    "time_et": close_hm,
                }
            )
            out.append(
                {
                    **base,
                    "event_type": "INDEX_REBALANCE",
                    "importance": "MEDIUM",
                    "title": "S&P 500 / Nasdaq-100 quarterly rebalance (effective after close)",
                    "scheduled_at": close_iso,
                    "time_et": close_hm,
                }
            )
        else:
            out.append(
                {
                    **base,
                    "event_type": "MONTHLY_OPEX",
                    "importance": "MEDIUM",
                    "title": "Monthly equity options expiration",
                    "scheduled_at": close_iso,
                    "time_et": close_hm,
                }
            )
    return out


def build_event_calendar(
    session_date: str,
    symbols: list[str],
    now: datetime,
    providers: EventProviders | None = None,
) -> tuple[dict[str, Any], list[str], bool]:
    """Returns (EventCalendar typed_output dict, limitations, any_macro_source_available)."""
    providers = providers or EventProviders()
    session = date.fromisoformat(session_date)
    limitations: list[str] = []
    sources: list[dict[str, Any]] = []
    trading = is_trading_day(session)

    # (a) market-wide events
    raw_events: list[dict[str, Any]] = []
    macro_ok = False
    for res in providers.macro():
        sources.extend(res.get("sources", []))
        limitations.extend(res.get("errors", []))
        if res.get("available"):
            macro_ok = True
            evs = res.get("events", [])
            dates = sorted(e["date"] for e in evs)
            if dates and not (dates[0] <= session_date <= dates[-1]):
                names = ", ".join(s["name"] for s in res.get("sources", []) if s.get("available"))
                limitations.append(f"SCHEDULE_NOT_COVERING_DATE: {names} lists {dates[0]}..{dates[-1]}")
            raw_events.extend(e for e in evs if e.get("date") == session_date)
    raw_events.extend(computed_events(session, now))
    sources.append(_source(COMPUTED_SOURCE, None, True, now.isoformat(), None))

    events: dict[str, dict[str, Any]] = {}
    for ev in raw_events:
        flagged = _with_flags(ev, session)
        events.setdefault(flagged["event_id"], flagged)
    market_events = sorted(events.values(), key=lambda e: (e.get("scheduled_at") or "", e["event_type"]))

    # (b) per-symbol earnings
    syms = sorted({s.strip().upper() for s in symbols if s and s.strip()})
    earnings: list[dict[str, Any]] = []
    if syms and trading:
        prev = previous_trading_day(session).isoformat()
        today_cal = providers.earnings(session_date)
        prev_cal = providers.earnings(prev)
        for cal in (today_cal, prev_cal):
            sources.append(
                _source(
                    f"nasdaq earnings calendar {cal.get('date')}",
                    cal.get("source_url"),
                    bool(cal.get("available")),
                    cal.get("retrieved_at"),
                    cal.get("error"),
                )
            )
            if cal.get("error"):
                limitations.append(cal["error"])
        found: set[str] = set()
        for sym in syms:
            t = (today_cal.get("by_symbol") or {}).get(sym)
            if t:
                found.add(sym)
                earnings.append(
                    _earn(
                        sym,
                        session_date,
                        t["timing"],
                        t["timing"] in ("BMO", "UNKNOWN"),
                        t,
                        "nasdaq earnings calendar",
                        today_cal,
                    )
                )
            p = (prev_cal.get("by_symbol") or {}).get(sym)
            if p and p["timing"] == "AMC":
                found.add(sym)
                earnings.append(_earn(sym, prev, "AMC", True, p, "nasdaq earnings calendar", prev_cal))
        if not (today_cal.get("available") and prev_cal.get("available")):
            # Nasdaq is comprehensive when up; fall back per symbol only when it is not.
            todo = [s for s in syms if s not in found][: providers.per_symbol_limit]
            if len(syms) - len(found) > len(todo):
                limitations.append(
                    f"EARNINGS_FALLBACK_TRUNCATED: checked {len(todo)} of {len(syms) - len(found)} symbols"
                )
            yf_today = _bounded_map(lambda s: providers.yf_timing(s, session_date), todo, providers)
            yf_prev = _bounded_map(lambda s: providers.yf_timing(s, prev), todo, providers)
            yf_errors = 0
            for sym in todo:
                a, b = yf_today.get(sym, {}), yf_prev.get(sym, {})
                if not a.get("available") or not b.get("available"):
                    yf_errors += 1
                if a.get("reports_on_day"):
                    timing = a.get("timing") or "UNKNOWN"
                    earnings.append(
                        _earn(
                            sym,
                            session_date,
                            timing,
                            timing in ("BMO", "UNKNOWN"),
                            {},
                            "yfinance",
                            a,
                            url="https://finance.yahoo.com",
                        )
                    )
                if b.get("reports_on_day") and b.get("timing") == "AMC":
                    earnings.append(_earn(sym, prev, "AMC", True, {}, "yfinance", b, url="https://finance.yahoo.com"))
            sources.append(
                _source(
                    "yfinance earnings dates (fallback)",
                    "https://finance.yahoo.com",
                    yf_errors < len(todo) or not todo,
                    now.isoformat(),
                    f"{yf_errors} symbol lookups failed" if yf_errors else None,
                )
            )
            if yf_errors:
                limitations.append(f"EARNINGS_TIMING_INCOMPLETE: {yf_errors} symbols unknown")
    elif not syms and trading:
        limitations.append("NO_SCAN_SYMBOLS: per-symbol earnings not checked (premarket scan unavailable)")

    # (c) LOG-ONLY prediction-market odds for today's FOMC decision / CPI release. They
    # are recorded for later offline evaluation and feed no flag or decision below.
    try:
        odds_res = providers.odds(session_date)
    except Exception as exc:  # an odds failure must never block the calendar
        logger.warning("event-calendar: polymarket odds failed: %s", exc)
        odds_res = {"odds": [], "sources": [], "limitations": [f"POLYMARKET_ERROR: {type(exc).__name__}"]}
    sources.extend(odds_res.get("sources", []))
    limitations.extend(odds_res.get("limitations", []))
    event_odds = list(odds_res.get("odds", []))

    open_dt, close_dt = _session_window(session)
    pre_start = datetime.combine(session, dtime(4, 0), tzinfo=ET)

    def _in(ev: dict, lo: datetime, hi: datetime | None) -> bool:
        at = ev.get("scheduled_at")
        return bool(at and hi and lo <= datetime.fromisoformat(at).astimezone(ET) < hi)

    typed = {
        "session_date": session_date,
        "generated_at": now.isoformat(),
        "is_trading_day": trading,
        "is_early_close": trading and is_early_close(session),
        "session_close_et": close_dt.strftime("%H:%M") if close_dt else None,
        "market_events": market_events,
        "earnings": sorted(earnings, key=lambda e: (e["symbol"], e["report_date"])),
        "symbols_checked": syms,
        "high_importance_in_session": any(
            e["importance"] == "HIGH" and e["during_regular_session"] for e in market_events
        ),
        "high_importance_premarket": any(
            e["importance"] == "HIGH" and _in(e, pre_start, open_dt) for e in market_events
        ),
        "sources": sources,
        "methodology_id": "event-calendar-v1",
        "event_odds": event_odds,
    }
    return typed, limitations, macro_ok


def _earn(
    sym: str, day: str, timing: str, affects: bool, row: dict, source: str, cal: dict, url: str | None = None
) -> dict[str, Any]:
    return {
        "symbol": sym,
        "report_date": day,
        "timing": timing,
        "affects_session_open": affects,
        "fiscal_quarter": row.get("fiscal_quarter"),
        "eps_forecast": row.get("eps_forecast"),
        "source": source,
        "source_url": url or cal.get("source_url"),
        "retrieved_at": cal.get("retrieved_at"),
    }


# ── Eligibility ───────────────────────────────────────────────────────────────


def liquidity_tier(price: float | None, avg_volume: float | None) -> tuple[str, float | None]:
    if not price or not avg_volume or price <= 0 or avg_volume <= 0:
        return "UNKNOWN", None
    adv = float(price) * float(avg_volume)
    for tier, floor in LIQUIDITY_TIERS:
        if adv >= floor:
            return tier, adv
    return "ILLIQUID", adv


def _num(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def build_eligibility(
    session_date: str,
    scan_rows: list[dict[str, Any]],
    now: datetime,
    providers: EventProviders | None = None,
    scan_intelligence_id: str | None = None,
) -> tuple[dict[str, Any], list[str], bool]:
    """Returns (EligibilityAssessment typed_output dict, limitations, halts_available)."""
    providers = providers or EventProviders()
    session = date.fromisoformat(session_date)
    limitations: list[str] = []

    halts = providers.halts()
    splits = providers.splits()
    sources = [
        _source(
            "nasdaqtrader trade halts",
            halts.get("source_url"),
            bool(halts.get("available")),
            halts.get("retrieved_at"),
            halts.get("error"),
        ),
        _source(
            "nasdaq split calendar",
            splits.get("source_url"),
            bool(splits.get("available")),
            splits.get("retrieved_at"),
            splits.get("error"),
        ),
    ]
    for res in (halts, splits):
        if res.get("error"):
            limitations.append(res["error"])

    rows = [r for r in scan_rows if r.get("symbol")]
    symbols = [str(r["symbol"]).strip().upper() for r in rows]
    checked = symbols[: providers.per_symbol_limit]
    if len(symbols) > len(checked):
        limitations.append(
            f"CORPORATE_ACTIONS_TRUNCATED: yfinance actions checked for top {len(checked)} of {len(symbols)} symbols"
        )
    actions = _bounded_map(providers.actions, checked, providers)
    yf_fail = sum(1 for s in checked if not actions.get(s, {}).get("available"))
    sources.append(
        _source(
            "yfinance corporate actions",
            "https://finance.yahoo.com",
            yf_fail < len(checked) or not checked,
            now.isoformat(),
            f"{yf_fail} symbol lookups failed" if yf_fail else None,
        )
    )
    if yf_fail:
        limitations.append(f"CORPORATE_ACTIONS_INCOMPLETE: {yf_fail} symbols failed")

    from alt_agi.adapters.nasdaq_public import halt_status  # noqa: PLC0415

    out: list[dict[str, Any]] = []
    for row, sym in zip(rows, symbols, strict=False):
        reasons: list[str] = []
        complete = True

        # Halts
        if halts.get("available"):
            hs = halt_status(halts.get("halts", []), sym, now)
        else:
            hs = {"status": "UNKNOWN", "reason_code": None, "halted_at": None, "resumption_trade_at": None}
            reasons.append("HALT_STATUS_UNKNOWN")
            complete = False
        if hs["status"] == "HALTED":
            reasons.append("HALTED")
        elif hs["status"] == "RESUMED_TODAY":
            reasons.append("RESUMED_TODAY_AFTER_HALT")

        # Corporate actions
        cas: list[dict[str, Any]] = []
        for sp in splits.get("splits", []):
            if sp["symbol"] != sym:
                continue
            kind = "STOCK_DIVIDEND" if sp.get("reverse") is None else ("REVERSE_SPLIT" if sp["reverse"] else "SPLIT")
            cas.append(
                {
                    "action_type": kind,
                    "ex_date": sp["ex_date"],
                    "ratio": sp.get("ratio"),
                    "value": None,
                    "source": "nasdaq split calendar",
                    "retrieved_at": splits.get("retrieved_at"),
                }
            )
        act = actions.get(sym)
        if act and act.get("available"):
            for a in act.get("actions", []):
                cas.append({**a, "source": "yfinance", "retrieved_at": act.get("retrieved_at")})
        elif sym in checked:
            reasons.append("CORPORATE_ACTIONS_UNKNOWN")
            complete = False
        dedup: dict[tuple, dict] = {}
        for ca in cas:
            ca["sessions_from_session_date"] = trading_day_offset(session, date.fromisoformat(ca["ex_date"]))
            dedup.setdefault((ca["action_type"], ca["ex_date"]), ca)
        cas = sorted(dedup.values(), key=lambda c: c["ex_date"])
        split_near = any(
            c["action_type"] in ("SPLIT", "REVERSE_SPLIT")
            and abs(c["sessions_from_session_date"]) <= SPLIT_WINDOW_SESSIONS
            for c in cas
        )
        if split_near:
            reasons.append("SPLIT_WITHIN_2_SESSIONS")
        if any(c["action_type"] == "DIVIDEND" and c["sessions_from_session_date"] == 0 for c in cas):
            reasons.append("EX_DIVIDEND_TODAY")

        # Liquidity
        price = _num(row.get("close"))
        tier, adv = liquidity_tier(price, _num(row.get("avg_volume_10d")))
        if tier == "UNKNOWN":
            reasons.append("LIQUIDITY_UNKNOWN")
            complete = False
        elif tier == "ILLIQUID":
            reasons.append("ILLIQUID")
        if price is not None and price < MIN_PRICE:
            reasons.append("PRICE_BELOW_MIN")

        out.append(
            {
                "symbol": sym,
                "eligible": not any(r in BLOCKING_REASONS for r in reasons),
                "reasons": reasons,
                "halt_status": hs["status"],
                "halt_reason_code": hs.get("reason_code"),
                "halted_at": hs.get("halted_at"),
                "resumption_trade_at": hs.get("resumption_trade_at"),
                "corporate_actions": cas,
                "split_within_2_sessions": split_near,
                "liquidity_tier": tier,
                "avg_dollar_volume": round(adv, 2) if adv is not None else None,
                "price": price,
                "data_complete": complete,
            }
        )

    eligible = sum(1 for s in out if s["eligible"])
    typed = {
        "session_date": session_date,
        "generated_at": now.isoformat(),
        "scan_intelligence_id": scan_intelligence_id,
        "symbols": out,
        "eligible_count": eligible,
        "ineligible_count": len(out) - eligible,
        "sources": sources,
        "policy_version": "eligibility-v1",
    }
    return typed, limitations, bool(halts.get("available"))
