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
import time
from typing import Any

import httpx

from alt_agi.adapters.data_errors import (
    ProviderInvalidData,
    ProviderRateLimited,
    error_from_exception,
)
from alt_agi.config import settings

logger = logging.getLogger(__name__)

_EDGAR_BASE = "https://efts.sec.gov"
_COMPANY_BASE = "https://data.sec.gov"
_MIN_REQUEST_GAP = 0.11  # SEC requests courtesy throttle ≥100ms
_last_request_time: float = 0.0


def _user_agent() -> str:
    ua = settings.SEC_EDGAR_USER_AGENT
    if ua:
        return ua
    return "alt-agi-intelligence-service/0.1 contact@example.com"


class SecEdgarAdapter:
    """Read-only SEC EDGAR filing retrieval."""

    # CIK lookup cache: symbol → CIK
    _cik_cache: dict[str, str] = {}

    async def _get(self, url: str, params: dict | None = None) -> Any:
        global _last_request_time
        # Courtesy throttle
        since_last = time.monotonic() - _last_request_time
        if since_last < _MIN_REQUEST_GAP:
            await asyncio.sleep(_MIN_REQUEST_GAP - since_last)

        headers = {
            "User-Agent": _user_agent(),
            "Accept": "application/json",
        }
        async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS, follow_redirects=True) as client:
            resp = await client.get(url, headers=headers, params=params or {})
        _last_request_time = time.monotonic()

        if resp.status_code == 429:
            raise ProviderRateLimited("EDGAR rate-limited — retry later")
        if resp.status_code >= 500:
            raise RuntimeError(f"EDGAR server error {resp.status_code}")
        resp.raise_for_status()
        return resp.json()

    async def lookup_cik(self, symbol: str) -> tuple[str | None, dict[str, Any] | None]:
        """(cik, data_error). ``(None, None)`` means EDGAR answered and has no such ticker;
        ``(None, error)`` means the lookup itself failed — not a fact about the company."""
        if symbol in self._cik_cache:
            return self._cik_cache[symbol], None
        if symbol.upper() in self._cik_cache:
            return self._cik_cache[symbol.upper()], None
        try:
            data = await self._get("https://www.sec.gov/files/company_tickers.json")
            if not isinstance(data, dict):
                raise ProviderInvalidData("company_tickers.json is not an object")
            # Cache every ticker from the one download (the file is ~1 MB; looking up 20
            # candidates must not fetch it 20 times).
            found: str | None = None
            for entry in data.values():
                if isinstance(entry, dict) and entry.get("ticker") and entry.get("cik_str") is not None:
                    t = str(entry["ticker"]).upper()
                    c = str(entry["cik_str"]).zfill(10)
                    self._cik_cache.setdefault(t, c)
                    if t == symbol.upper():
                        found = c
            if found:
                self._cik_cache[symbol] = found
                return found, None
        except Exception as exc:
            logger.debug("CIK lookup failed for %s: %s", symbol, exc)
            return None, error_from_exception("sec-edgar", exc, absence="filings", symbol=symbol)
        return None, None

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
    def _parse_recent(recent: dict, cik: str, forms: list[str] | None,
                      max_results: int) -> list[dict[str, Any]]:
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
            filings.append({
                "accession_no": accessions[i] if i < len(accessions) else None,
                "form": form,
                "filed_at": dates_field[i] if i < len(dates_field) else None,
                "description": descriptions[i] if i < len(descriptions) else None,
                "items": [
                    it.strip() for it in (items_field[i] if i < len(items_field) else "").split(",")
                    if it.strip()
                ],
                "accepted_at": accepted_field[i] if i < len(accepted_field) else None,
                "source": "SEC_EDGAR",
                "cik": cik,
            })

        return filings

    async def full_text_search(
        self, query: str, *, max_results: int = 5
    ) -> list[dict[str, Any]]:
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
            results.append({
                "accession_no": src.get("accession_no"),
                "entity_name": src.get("entity_name"),
                "form": src.get("form_type"),
                "filed_at": src.get("file_date"),
                "description": src.get("file_num"),
                "source": "SEC_EDGAR",
            })
        return results
