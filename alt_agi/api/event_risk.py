"""Event-calendar and eligibility convenience endpoints (PUBLIC_OBSERVATION).

GET /v1/market-data/event-calendar?session_date=   — EventCalendar for a session
GET /v1/market-data/eligibility?session_date=      — EligibilityAssessment for a session

Both return the published intelligence record when one exists (the point-in-time
record of what was known premarket). With ``live=true`` — or when nothing has been
published — the typed output is computed on demand from the adapters and returned
with ``published=false`` (it is not stored).
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query

from alt_agi.api.auth import require_token
from alt_agi.market_calendar import session_date_et
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import IntelligenceRepo

router = APIRouter(prefix="/v1/market-data", tags=["market-data"])


def _provider_executor():
    """Provider calls run on the bounded pipeline pool, never the default executor
    that API handlers share (a hung upstream must not starve the API)."""
    from alt_agi.pipeline.runner import get_executor  # noqa: PLC0415
    return get_executor()


def _session(session_date: str | None) -> str:
    if session_date is None:
        return session_date_et()
    try:
        date.fromisoformat(session_date)
    except ValueError:
        raise HTTPException(status_code=422, detail="session_date must be YYYY-MM-DD") from None
    return session_date


async def _latest(typed_output_type: str, session_date: str) -> dict | None:
    rows = await IntelligenceRepo(get_duck()).list(
        typed_output_type=typed_output_type, session_date=session_date, environment=None,
        exclude_expired=False, exclude_fixtures=True, exclude_superseded=True, limit=1,
    )
    return rows[0] if rows else None


def _published(rec: dict, key: str) -> dict:
    return {
        "available": True,
        "published": True,
        "session_date": (rec.get("context") or {}).get("session_date"),
        "intelligence_id": rec.get("intelligence_id"),
        "as_of": rec.get("as_of"),
        "status": rec.get("status"),
        key: rec.get("typed_output"),
        "limitations": rec.get("limitations", []),
        "source_type": "PUBLIC_OBSERVATION",
    }


def _symbols(raw: str | None) -> list[str]:
    return [s.strip().upper() for s in (raw or "").split(",") if s.strip()]


@router.get("/event-calendar")
async def event_calendar(
    session_date: str | None = Query(None, description="YYYY-MM-DD ET (default: today)"),
    symbols: str | None = Query(None, description="Comma-separated symbols for live earnings lookup"),
    live: bool = Query(False, description="Compute now from sources instead of the published record"),
    _auth=Depends(require_token),
) -> dict:
    """Macro events (FOMC, CPI, PPI, NFP, retail sales, GDP, PCE), OPEX / triple
    witching / index rebalances, NYSE early closes and scan-symbol earnings timing
    (BMO / AMC / UNKNOWN) for one session. Every entry has source + retrieved_at.
    """
    sd = _session(session_date)
    if not live:
        rec = await _latest("EventCalendar", sd)
        if rec is not None:
            return _published(rec, "event_calendar")
    syms = _symbols(symbols)
    if not syms:
        scan = await _latest("PremktScanResult", sd)
        syms = [c.get("symbol") for c in ((scan or {}).get("typed_output") or {}).get("candidates", [])
                if c.get("symbol")]
    from alt_agi.pipeline.event_risk import build_event_calendar  # noqa: PLC0415
    typed, limitations, macro_ok = await asyncio.get_running_loop().run_in_executor(
        _provider_executor(), build_event_calendar, sd, syms, datetime.now(timezone.utc))
    return {"available": macro_ok, "published": False, "session_date": sd, "event_calendar": typed,
            "limitations": limitations, "source_type": "PUBLIC_OBSERVATION"}


@router.get("/eligibility")
async def eligibility(
    session_date: str | None = Query(None, description="YYYY-MM-DD ET (default: today)"),
    symbols: str | None = Query(None, description="Restrict / extend the assessed symbols (live mode)"),
    live: bool = Query(False, description="Compute now from sources instead of the published record"),
    _auth=Depends(require_token),
) -> dict:
    """Per-symbol tradability: trade-halt status, splits/dividends near the session
    (split within ±2 sessions → ineligible: it distorts ATR/RVOL), liquidity tier
    from average dollar volume, and ``eligible`` + reason codes.

    Log-only for the ORB worker until it adopts the contract (AGENTS.md).
    """
    sd = _session(session_date)
    if not live:
        rec = await _latest("EligibilityAssessment", sd)
        if rec is not None:
            return _published(rec, "eligibility")
    scan = await _latest("PremktScanResult", sd)
    rows = list(((scan or {}).get("typed_output") or {}).get("candidates", []))
    wanted = _symbols(symbols)
    if wanted:
        by_sym = {str(r.get("symbol", "")).upper(): r for r in rows}
        rows = [by_sym.get(s, {"symbol": s}) for s in wanted]
    if not rows:
        return {"available": False, "published": False, "session_date": sd, "eligibility": None,
                "limitations": ["NO_SYMBOLS: no premarket scan for this session and no symbols given"],
                "source_type": "PUBLIC_OBSERVATION"}
    from alt_agi.pipeline.event_risk import build_eligibility  # noqa: PLC0415
    typed, limitations, halts_ok = await asyncio.get_running_loop().run_in_executor(
        _provider_executor(), lambda: build_eligibility(sd, rows, datetime.now(timezone.utc),
                                        scan_intelligence_id=(scan or {}).get("intelligence_id")))
    return {"available": halts_ok, "published": False, "session_date": sd, "eligibility": typed,
            "limitations": limitations, "source_type": "PUBLIC_OBSERVATION"}


@router.get("/catalyst-vetoes")
async def catalyst_vetoes(
    symbols: str = Query(..., max_length=400, description="Comma-separated symbols (at most 30)"),
    session_date: str | None = Query(None, description="YYYY-MM-DD ET (default: today)"),
    _auth=Depends(require_token),
) -> dict:
    """Intraday catalyst veto for the ORB worker's remaining candidates: SEC filings
    accepted since the previous session's close that make a long breakout a bad bet
    (priced / registered offering, PIPE, delisting, non-reliance, bankruptcy, late
    filing). Deterministic, public data, cached 90 s per symbol. Skip-only for the
    worker. A symbol that could not be checked is UNAVAILABLE and is not vetoed."""
    sd = _session(session_date)
    syms = _symbols(symbols)
    if not syms:
        raise HTTPException(status_code=422, detail="symbols is required")
    from alt_agi.pipeline.catalyst_veto import MAX_SYMBOLS, check_symbols  # noqa: PLC0415
    if len(set(syms)) > MAX_SYMBOLS:
        raise HTTPException(status_code=422, detail=f"at most {MAX_SYMBOLS} symbols")
    return await check_symbols(date.fromisoformat(sd), syms)
