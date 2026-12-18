"""Intraday catalyst veto: SEC filings that make a long opening-range breakout a bad bet.

Deterministic, no LLM, public data only (SEC EDGAR submissions). For each symbol the
ORB worker still has as a candidate, look at the issuer's filings accepted since the
previous session's close. Veto the symbol (skip-only) when any of them is a negative
catalyst:

==========================  ==========================================================
reason                      rule
==========================  ==========================================================
OFFERING_PRICED †           424B1 / 424B4 / 424B5 prospectus (priced offering or shelf
                            takedown). Not 424B2 / 424B3: banks file 424B2 structured-note
                            supplements daily and 424B3 is mostly resale/merger paperwork.
                            Ignored for financial issuers (SIC 6000–6299: banks, credit,
                            brokers), whose prospectuses are routine debt programmes.
OFFERING_REGISTERED         S-1 / F-1 (new registration statement, not amendments; not
                            S-3 / S-3ASR shelves, which are routine for large caps).
                            Ignored for filers without an SIC code and for trusts (SIC
                            6189 asset-backed, 6221 commodity, 6726 unit investment trusts):
                            their registrations are product launches, not dilution.
UNREGISTERED_EQUITY_SALE †  8-K item 3.02 (PIPE / private placement, but also routine
                            stock-for-acquisition and convertible-note conversions)
DELISTING †                 8-K item 3.01 (notice of delisting / listing-rule failure, but
                            also voluntary exchange transfers and debt-series notices)
DELISTING_FORM25 †          Form 25 / 25-NSE
NON_RELIANCE                8-K item 4.02 (prior financial statements cannot be relied on)
BANKRUPTCY                  8-K item 1.03
LATE_FILING                 NT 10-K / NT 10-Q / NT 20-F
==========================  ==========================================================

† Observe-only (reported in ``observed``, never vetoes): EDGAR submissions do not say
whether a 424B5 takedown, a Form 25 or an 8-K item 3.01 concerns the common stock, a debt
series or a voluntary exchange transfer, nor whether an item 3.02 sale is a dilutive PIPE,
so these reasons would block good large-cap entries on routine paperwork until measured.

8-K items are read from the original 8-K only: an 8-K/A re-files an event already
disclosed (usually days earlier, often only to add exhibits), so it is not news today.

Budget: the whole request is bounded (CHECK_BUDGET_SECONDS, under the worker's timeout);
symbols not checked in time are UNAVAILABLE (fail open). A past session is evaluated as of
its close (point-in-time).

Fail open: a symbol whose filings cannot be fetched is ``UNAVAILABLE`` and not vetoed
(the veto only ever removes AI influence from the decision to skip; an outage must not
block the strategy). A symbol with no EDGAR registrant (most ETFs) is ``NOT_FOUND``.

Acceptance times: EDGAR's ``acceptanceDateTime`` carries a ``Z`` suffix, but its clock
is documented inconsistently, so the time is read as US/Eastern wall-clock time. That is
the later of the two readings, so a filing made during the session is never missed. The
cost is that a filing from the previous afternoon can be counted.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, UTC
from typing import Any

from alt_agi.contracts.core import SourceType
from alt_agi.market_calendar import ET, previous_trading_day, session_close_et
from alt_agi.runtime import get_runtime

METHOD_VERSION = "catalyst-veto-v1"
OFFERING_PRICED_FORMS = frozenset({"424B1", "424B4", "424B5"})
OFFERING_REGISTERED_FORMS = frozenset({"S-1", "F-1"})
LATE_FILING_FORMS = frozenset({"NT 10-K", "NT 10-Q", "NT 20-F"})
DELISTING_FORMS = frozenset({"25", "25-NSE"})
ITEM_REASONS = {"3.02": "UNREGISTERED_EQUITY_SALE", "3.01": "DELISTING", "4.02": "NON_RELIANCE", "1.03": "BANKRUPTCY"}
REASONS = (
    "OFFERING_PRICED",
    "OFFERING_REGISTERED",
    "UNREGISTERED_EQUITY_SALE",
    "DELISTING",
    "DELISTING_FORM25",
    "NON_RELIANCE",
    "BANKRUPTCY",
    "LATE_FILING",
)
# Reported but NOT vetoing: EDGAR submissions do not say whether a 424B5 takedown or a Form 25
# concerns equity or a debt series (a maturing note's Form 25, a corporate bond takedown), so
# these would sticky-block good large-cap entries. Observed until measured.
# 8-K item 3.01 too: voluntary exchange transfers (NYSE↔Nasdaq) and debt-series delisting
# notices file it, so it misfires on large caps the same way.
# 8-K item 3.02 too: stock issued in acquisitions / note conversions files it, not only PIPEs.
OBSERVE_ONLY: frozenset[str] = frozenset(
    {"OFFERING_PRICED", "DELISTING_FORM25", "DELISTING", "UNREGISTERED_EQUITY_SALE"}
)
CHECK_BUDGET_SECONDS = 12.0  # whole request: under the worker's 20 s timeout
PER_SYMBOL_TIMEOUT_SECONDS = 4.0
FINANCIAL_SIC = range(6000, 6300)
# Trust registrants (asset-backed, commodity, unit investment trusts): S-1/F-1 launches a
# product, it does not dilute an operating company's equity.
TRUST_SIC = frozenset({6189, 6221, 6726})
MAX_SYMBOLS = 30
CACHE_TTL_SECONDS = 90.0


def window_start(session_date: date) -> datetime:
    """The previous trading day's close (ET, early closes honoured), as UTC."""
    prev = previous_trading_day(session_date)
    close = session_close_et(prev)
    if close is None:  # defensive: previous_trading_day always returns a session
        close = datetime.combine(prev, dtime(16, 0), tzinfo=ET)
    return close.astimezone(UTC)


def accepted_utc(raw: Any) -> datetime | None:
    """EDGAR acceptanceDateTime read as US/Eastern wall-clock time (see module doc)."""
    if not raw:
        return None
    s = str(raw).strip().rstrip("Z")
    try:
        naive = datetime.fromisoformat(s.split(".")[0])
    except ValueError:
        return None
    return naive.replace(tzinfo=None).replace(tzinfo=ET).astimezone(UTC)


def _sic(raw: Any) -> int | None:
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def assess(
    filings: list[dict[str, Any]], *, sic: Any, since: datetime, until: datetime | None = None
) -> dict[str, Any]:
    """Pure rule evaluation for one issuer. Returns {veto, reasons, matched}."""
    sic_code = _sic(sic)
    financial = (sic_code or 0) in FINANCIAL_SIC
    registration_exempt = sic_code is None or sic_code == 0 or sic_code in TRUST_SIC
    reasons: set[str] = set()
    matched: list[dict[str, Any]] = []
    for f in filings:
        if not isinstance(f, dict):
            continue
        at = accepted_utc(f.get("accepted_at"))
        if at is None or at < since or (until is not None and at > until):
            continue
        form = str(f.get("form") or "").strip().upper()
        hit: list[str] = []
        if form in OFFERING_PRICED_FORMS and not financial:
            hit.append("OFFERING_PRICED")
        if form in OFFERING_REGISTERED_FORMS and not registration_exempt:
            hit.append("OFFERING_REGISTERED")
        if form in LATE_FILING_FORMS:
            hit.append("LATE_FILING")
        if form in DELISTING_FORMS:
            hit.append("DELISTING_FORM25")
        if form == "8-K":  # the original only; an 8-K/A re-files an earlier event
            for item in f.get("items") or []:
                r = ITEM_REASONS.get(str(item).strip())
                if r:
                    hit.append(r)
        if hit:
            reasons.update(hit)
            matched.append(
                {
                    "form": form,
                    "items": list(f.get("items") or []),
                    "accepted_at": f.get("accepted_at"),
                    "accession_no": f.get("accession_no"),
                    "reasons": sorted(set(hit)),
                }
            )
    vetoing = [r for r in REASONS if r in reasons and r not in OBSERVE_ONLY]
    observed = [r for r in REASONS if r in reasons and r in OBSERVE_ONLY]
    return {"veto": bool(vetoing), "reasons": vetoing, "observed": observed, "matched": matched}


# ── service (EDGAR, cached) ───────────────────────────────────────────────────


@dataclass
class VetoCheckCache:
    """(session_date, symbol) -> (monotonic time, result); on ``AppRuntime``."""

    entries: dict[tuple[str, str], tuple[float, dict[str, Any]]] = field(default_factory=dict)


def _cache() -> dict[tuple[str, str], tuple[float, dict[str, Any]]]:
    return get_runtime().slot(VetoCheckCache).entries


def _clear_cache() -> None:
    _cache().clear()


def _err_text(err: Any) -> str | None:
    if not err:
        return None
    if isinstance(err, dict):
        return f"{err.get('provider', 'sec-edgar')} {err.get('kind', 'error')}"
    return type(err).__name__


async def _check_one(adapter: Any, symbol: str, session_date: date, since: datetime, now: datetime) -> dict[str, Any]:
    key = (session_date.isoformat(), symbol)
    hit = _cache().get(key)
    if hit and time.monotonic() - hit[0] < CACHE_TTL_SECONDS:
        return hit[1]
    cik, err = await adapter.lookup_cik(symbol)
    if cik is None:
        out: dict[str, Any] = {
            "status": "UNAVAILABLE" if err else "NOT_FOUND",
            "veto": False,
            "reasons": [],
            "observed": [],
            "matched": [],
            "error": _err_text(err),
        }
    else:
        filings, meta, ferr = await adapter.fetch_submissions(cik)
        if ferr:
            out = {
                "status": "UNAVAILABLE",
                "veto": False,
                "reasons": [],
                "observed": [],
                "matched": [],
                "error": _err_text(ferr),
            }
        else:
            out = {
                "status": "CHECKED",
                **assess(filings, sic=(meta or {}).get("sic"), since=since, until=now),
                "error": None,
            }
    out = {**out, "checked_at": now.isoformat()}
    _cache()[key] = (time.monotonic(), out)
    return out


async def check_symbols(
    session_date: date, symbols: list[str], *, adapter: Any = None, now: datetime | None = None
) -> dict[str, Any]:
    """The ``CatalystVetoes`` payload for ``symbols`` (deduplicated, at most MAX_SYMBOLS)."""
    if adapter is None:
        from alt_agi.adapters.sec_edgar import SecEdgarAdapter  # noqa: PLC0415

        adapter = SecEdgarAdapter()
    now = now or datetime.now(UTC)
    since = window_start(session_date)
    # point-in-time: a past session is evaluated as of its close, never with later filings
    close = session_close_et(session_date)
    until = min(now, close.astimezone(UTC)) if close is not None else now
    syms = list(dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()))[:MAX_SYMBOLS]
    results: dict[str, dict[str, Any]] = {}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CHECK_BUDGET_SECONDS
    for s in syms:  # sequential: the adapter enforces SEC's courtesy throttle
        left = deadline - loop.time()
        if left <= 0.2:
            results[s] = {
                "status": "UNAVAILABLE",
                "veto": False,
                "reasons": [],
                "observed": [],
                "matched": [],
                "error": "time budget exhausted",
                "checked_at": now.isoformat(),
            }
            continue
        try:
            results[s] = await asyncio.wait_for(
                _check_one(adapter, s, session_date, since, until), min(PER_SYMBOL_TIMEOUT_SECONDS, left)
            )
        except Exception as exc:  # noqa: BLE001 — one symbol never fails the batch
            results[s] = {
                "status": "UNAVAILABLE",
                "veto": False,
                "reasons": [],
                "observed": [],
                "matched": [],
                "error": type(exc).__name__,
                "checked_at": now.isoformat(),
            }
    limitations = []
    n_unavail = sum(1 for r in results.values() if r["status"] == "UNAVAILABLE")
    if n_unavail:
        limitations.append(f"EDGAR_UNAVAILABLE: {n_unavail} symbol(s) not checked (not vetoed)")
    return {
        "method_version": METHOD_VERSION,
        "session_date": session_date.isoformat(),
        "window_start": since.isoformat(),
        "as_of": now.isoformat(),
        "vetoed": sorted(s for s, r in results.items() if r["veto"]),
        "observed": sorted(s for s, r in results.items() if r.get("observed")),
        "observe_only_reasons": sorted(OBSERVE_ONLY),
        "symbols": results,
        "limitations": limitations,
        "source_type": SourceType.PUBLIC_OBSERVATION.value,
        "source": "SEC EDGAR submissions (data.sec.gov)",
    }
