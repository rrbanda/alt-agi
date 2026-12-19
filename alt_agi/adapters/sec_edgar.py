"""SEC EDGAR adapter — permitted, documented company filing retrieval.

Uses EDGAR full-text search and company facts APIs.
Implements: identifiable User-Agent, rate throttling (100ms between requests),
            explicit source provenance.

Data usage: EDGAR full-text search is free and publicly permitted.
See: https://efts.sec.gov/LATEST/search-index?q= (documented API).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from alt_agi.adapters.data_errors import (
    ProviderInvalidData,
    ProviderRateLimited,
    error_from_exception,
)
from alt_agi.config import settings
from alt_agi.runtime import get_runtime

logger = logging.getLogger(__name__)

_EDGAR_BASE = "https://efts.sec.gov"
_COMPANY_BASE = "https://data.sec.gov"
_MIN_REQUEST_GAP = 0.11  # SEC requests courtesy throttle ≥100ms
CIK_CACHE_TTL_SECONDS = 24 * 3600.0
_TICKERS_LOADED_KEY = "\x00company_tickers_loaded"


@dataclass
class EdgarClientState:
    """Process-wide SEC EDGAR courtesy throttle + CIK cache (on ``AppRuntime``)."""

    next_request_slot: float = 0.0  # time.monotonic() of the next free request slot
    throttle_lock: threading.Lock = field(default_factory=threading.Lock)
    # CIK lookup cache: symbol → (CIK, monotonic time cached); expires after CIK_CACHE_TTL_SECONDS
    cik_cache: dict[str, Any] = field(default_factory=dict)
    # Registrant name per ticker from the same company_tickers.json download (news relevance).
    company_names: dict[str, str] = field(default_factory=dict)


def _remember_names(tickers_json: dict[str, Any]) -> None:
    """Registrant names from company_tickers.json (for the news relevance filter)."""
    edgar_state().company_names.update(
        {
            str(e["ticker"]).upper(): str(e["title"])
            for e in tickers_json.values()
            if isinstance(e, dict) and e.get("ticker") and e.get("title")
        }
    )


def edgar_state() -> EdgarClientState:
    return get_runtime().slot(EdgarClientState)


def _reserve_request_slot() -> float:
    """Reserve the next request slot; returns the seconds to wait before sending."""
    st = edgar_state()
    with st.throttle_lock:
        now = time.monotonic()
        slot = max(now, st.next_request_slot)
        st.next_request_slot = slot + _MIN_REQUEST_GAP
        return slot - now


def _cache_get(cache: dict[str, Any], key: str, now: float) -> str | None:
    """Fresh CIK for ``key`` or None (expired entries are dropped)."""
    entry = cache.get(key)
    if isinstance(entry, str):  # plain value (pre-TTL format): treat as fresh
        return entry
    if isinstance(entry, tuple) and len(entry) == 2:
        if now - entry[1] < CIK_CACHE_TTL_SECONDS:
            return entry[0] or None
        cache.pop(key, None)
    return None


def _user_agent() -> str:
    ua = settings.SEC_EDGAR_USER_AGENT
    if ua:
        return ua
    return "alt-agi-intelligence-service/0.1 contact@example.com"


class SecEdgarAdapter:
    """Read-only SEC EDGAR filing retrieval."""

    @property
    def _cik_cache(self) -> dict[str, Any]:
        """The process-wide CIK cache (``edgar_state().cik_cache``)."""
        return edgar_state().cik_cache

    async def _get(self, url: str, params: dict | None = None) -> Any:
        # Courtesy throttle: each request reserves the next free slot under a lock, so
        # concurrent requests (coroutines or threads) are spaced ≥ _MIN_REQUEST_GAP apart.
        wait = _reserve_request_slot()
        if wait > 0:
            await asyncio.sleep(wait)

        headers = {
            "User-Agent": _user_agent(),
            "Accept": "application/json",
        }
        async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS, follow_redirects=True) as client:
            resp = await client.get(url, headers=headers, params=params or {})

        if resp.status_code == 429:
            raise ProviderRateLimited("EDGAR rate-limited — retry later")
        if resp.status_code >= 500:
            raise RuntimeError(f"EDGAR server error {resp.status_code}")
        resp.raise_for_status()
        return resp.json()

    async def lookup_cik(self, symbol: str) -> tuple[str | None, dict[str, Any] | None]:
        """(cik, data_error). ``(None, None)`` means EDGAR answered and has no such ticker;
        ``(None, error)`` means the lookup itself failed — not a fact about the company.

        Entries expire after ``CIK_CACHE_TTL_SECONDS`` (tickers are reassigned). While the
        last company_tickers.json download is fresh, an unknown ticker is answered from it
        (no re-download per unknown symbol)."""
        now = time.monotonic()
        sym = symbol.upper()
        hit = _cache_get(self._cik_cache, sym, now) or _cache_get(self._cik_cache, symbol, now)
        if hit:
            return hit, None
        loaded = self._cik_cache.get(_TICKERS_LOADED_KEY)
        if isinstance(loaded, tuple) and now - loaded[1] < CIK_CACHE_TTL_SECONDS:
            return None, None
        try:
            data = await self._get("https://www.sec.gov/files/company_tickers.json")
            if not isinstance(data, dict):
                raise ProviderInvalidData("company_tickers.json is not an object")
            # Cache every ticker from the one download (the file is ~1 MB; looking up 20
            # candidates must not fetch it 20 times).
            found: str | None = None
            now = time.monotonic()
            for entry in data.values():
                if isinstance(entry, dict) and entry.get("ticker") and entry.get("cik_str") is not None:
                    t = str(entry["ticker"]).upper()
                    c = str(entry["cik_str"]).zfill(10)
                    current = _cache_get(self._cik_cache, t, now)
                    if current is None or current == c:
                        self._cik_cache[t] = (c, now)
                    if t == sym and found is None:
                        found = c
            self._cik_cache[_TICKERS_LOADED_KEY] = ("", now)
            _remember_names(data)
            if found:
                self._cik_cache[sym] = (found, now)
                return found, None
        except Exception as exc:
            logger.debug("CIK lookup failed for %s: %s", symbol, exc)
            return None, error_from_exception("sec-edgar", exc, absence="filings", symbol=symbol)
        return None, None

    async def company_name(self, symbol: str) -> str | None:
        """Registrant name for a ticker (e.g. "Tesla, Inc."), from company_tickers.json;
        None when unknown or EDGAR is unreachable."""
        await self.lookup_cik(symbol)
        return edgar_state().company_names.get(symbol.upper())

    async def cik_for_ticker(self, symbol: str) -> str | None:
        """Look up CIK for a ticker using EDGAR company tickers JSON (None on any failure)."""
        cik, _err = await self.lookup_cik(symbol)
        return cik

    async def fetch_filings(
        self, cik: str, *, forms: list[str] | None = None, max_results: int = 10
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """(filings, data_error). A failed or malformed fetch returns an error, never a
        silent empty list that would read as "no filings"."""
        try:
            data = await self._get(f"{_COMPANY_BASE}/submissions/CIK{cik.zfill(10)}.json")
            if not isinstance(data, dict):
                raise ProviderInvalidData("submissions response is not an object")
            recent = (data.get("filings") or {}).get("recent", {})
            if not isinstance(recent, dict) or not isinstance(recent.get("form", []), list):
                raise ProviderInvalidData("submissions response has no filings.recent.form list")
        except Exception as exc:
            logger.debug("EDGAR submissions fetch failed cik=%s: %s", cik, exc)
            return [], error_from_exception("sec-edgar", exc, absence="filings")
        return self._parse_recent(recent, cik, forms, max_results), None

    async def fetch_submissions(
        self, cik: str, *, max_results: int = 200
    ) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any] | None]:
        """(recent filings of every form, issuer meta {sic, name}, data_error) in one request."""
        try:
            data = await self._get(f"{_COMPANY_BASE}/submissions/CIK{cik.zfill(10)}.json")
            if not isinstance(data, dict):
                raise ProviderInvalidData("submissions response is not an object")
            recent = (data.get("filings") or {}).get("recent", {})
            if not isinstance(recent, dict) or not isinstance(recent.get("form", []), list):
                raise ProviderInvalidData("submissions response has no filings.recent.form list")
        except Exception as exc:
            logger.debug("EDGAR submissions fetch failed cik=%s: %s", cik, exc)
            return [], {}, error_from_exception("sec-edgar", exc, absence="filings")
        meta = {"sic": data.get("sic"), "name": data.get("name")}
        return self._parse_recent(recent, cik, None, max_results), meta, None

    async def recent_filings(
        self, cik: str, *, forms: list[str] | None = None, max_results: int = 10
    ) -> list[dict[str, Any]]:
        """Retrieve recent SEC filings for a CIK.

        Returns list of filing dicts with: accession_no, form, filed_at, description,
        items (8-K item numbers; 2.02 = Results of Operations, i.e. earnings),
        accepted_at (EDGAR acceptance timestamp — when the filing became public).
        Prefer ``fetch_filings``: this wrapper cannot tell "no filings" from a failure.
        """
        filings, _err = await self.fetch_filings(cik, forms=forms, max_results=max_results)
        return filings

    @staticmethod
    def _parse_recent(recent: dict, cik: str, forms: list[str] | None, max_results: int) -> list[dict[str, Any]]:
        filings: list[dict] = []
        forms_field = recent.get("form", [])
        dates_field = recent.get("filingDate", [])
        accessions = recent.get("accessionNumber", [])
        descriptions = recent.get("primaryDocDescription", [])
        items_field = recent.get("items", [])  # 8-K item numbers, e.g. "2.02,9.01"
        accepted_field = recent.get("acceptanceDateTime", [])  # e.g. "2026-12-16T07:02:11.000Z"

        # Scan the full recent list: frequent filers (Form 4s) can push the
        # matching forms far down, so no positional cap before the form filter.
        for i, form in enumerate(forms_field):
            if forms and form not in forms:
                continue
            if len(filings) >= max_results:
                break
            filings.append(
                {
                    "accession_no": accessions[i] if i < len(accessions) else None,
                    "form": form,
                    "filed_at": dates_field[i] if i < len(dates_field) else None,
                    "description": descriptions[i] if i < len(descriptions) else None,
                    "items": [
                        it.strip() for it in (items_field[i] if i < len(items_field) else "").split(",") if it.strip()
                    ],
                    "accepted_at": accepted_field[i] if i < len(accepted_field) else None,
                    "source": "SEC_EDGAR",
                    "cik": cik,
                }
            )

        return filings

    async def full_text_search(self, query: str, *, max_results: int = 5) -> list[dict[str, Any]]:
        """EDGAR full-text search for filings containing query terms."""
        try:
            data = await self._get(
                f"{_EDGAR_BASE}/LATEST/search-index",
                {"q": query, "dateRange": "custom", "startdt": "2024-01-01"},
            )
        except Exception as exc:
            logger.debug("EDGAR search failed query=%r: %s", query, exc)
            return []

        hits = data.get("hits", {}).get("hits", [])
        results = []
        for hit in hits[:max_results]:
            src = hit.get("_source", {})
            results.append(
                {
                    "accession_no": src.get("accession_no"),
                    "entity_name": src.get("entity_name"),
                    "form": src.get("form_type"),
                    "filed_at": src.get("file_date"),
                    "description": src.get("file_num"),
                    "source": "SEC_EDGAR",
                }
            )
        return results
