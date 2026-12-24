"""Data scope of evidence: which ledger entries hold only public data, whether a claim
is public, and the leak guard (free text naming data the run saw only in non-public
evidence)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from alt_agi.agent_tier.evidence.entries import (
    RECORD_READ_TOOLS,
    Entries,
    as_dict,
    ids,
    ledger,
    own_entries,
    ref_inputs,
)
from alt_agi.config import settings
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.contracts.core import SourceType

_PUBLIC_TOOLS = frozenset({"get_market_data"})
_PUBLIC = SourceType.PUBLIC_OBSERVATION.value
_MAX_CALC_DEPTH = 5


def _source_type(item: Any) -> Any:
    ctx = as_dict(item.get("context")) if isinstance(item, dict) else {}
    return ctx.get("source_type") or (item or {}).get("source_type")


def _record_is_public(payload: dict[str, Any]) -> bool:
    ctx = as_dict(payload.get("context"))
    return (ctx.get("source_type") or payload.get("source_type")) == _PUBLIC


def _list_is_public(payload: dict[str, Any]) -> bool:
    raw_items = payload.get("items")
    items = raw_items if isinstance(raw_items, list) else []
    return all(_source_type(item) == _PUBLIC for item in items)


def _calc_is_public(entry: dict[str, Any], entries: Entries, depth: int) -> bool:
    refs = ref_inputs(entry)
    return all(r in entries and entry_is_public(entries[r], entries, depth + 1) for r in refs)


def _ops_is_public(entry: dict[str, Any]) -> bool:
    """get_ops_status is public unless it shows an alert tagged paper / live."""
    payload = entry.get("payload")
    alerts = payload.get("alerts_firing") if isinstance(payload, dict) else None
    return bool(entry.get("payload_kept")) and all(
        (a or {}).get("environment") in (None, "public") for a in alerts or []
    )


def entry_is_public(entry: dict[str, Any], entries: Entries, _depth: int = 0) -> bool:
    """True when a ledger entry holds only public data (PUBLIC_OBSERVATION records,
    public market data, or a calc over public entries). Unknown → not public."""
    tool = entry.get("tool")
    payload = entry.get("payload")
    if tool in _PUBLIC_TOOLS or (tool == "get_ops_status" and _ops_is_public(entry)):
        return True
    if not entry.get("payload_kept") or not isinstance(payload, dict):
        return False
    if tool in RECORD_READ_TOOLS:
        return _record_is_public(payload)
    if tool == "list_intelligence":
        return _list_is_public(payload)
    if tool == "calc" and _depth < _MAX_CALC_DEPTH:
        return _calc_is_public(entry, entries, _depth)
    return False


def all_public(cited: list[str], entries: Entries) -> bool:
    return bool(cited) and all(i in entries and entry_is_public(entries[i], entries) for i in cited)


def claim_is_public(grounded: list[str], record_ids: list[str], entries: Entries, run_id: str) -> bool:
    """A single claim's own data scope (e.g. one PIPELINE_AUDIT defect): public iff every
    evidence entry it cites (``grounded_in``, minted in ``run_id``) is public data and every
    record it names (``record_ids``) was read in full by one of those public cited reads.
    Unknown / foreign / non-public anything → not public (fail closed)."""
    own = own_entries(entries, run_id)
    grounded = list(dict.fromkeys(grounded or []))
    if not all_public(grounded, own):
        return False
    public_reads = {own[g].get("source_reference") for g in grounded if own[g].get("tool") in RECORD_READ_TOOLS}
    return all(r in public_reads for r in record_ids or [])


def claim_record_ids(item: dict[str, Any]) -> list[str]:
    d = as_dict(item.get("details"))
    return ids(d.get("record_ids"))


# ── leak guard for public findings (text naming non-public data) ─────────────
# A claim's citations can all be public while its free text names something the run saw
# in non-public evidence (a paper record id, a symbol held in the paper account). Those
# tokens are what a public issue must never carry.
DEFECT_FREE_TEXT_FIELDS = ("statement", "expected", "observed", "check", "fix_area")
_TOKEN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.:/-]*[A-Za-z0-9])?")
_SYMBOL = re.compile(r"^[A-Z]{2,5}$")
_ENUM = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$")
_NUMERIC = re.compile(r"^[0-9.:+/TZ%-]+$")
# Plain-English number-words ("2-ranked", "5-minute", "20-day") identify nothing (#178).
_NUMBER_WORD = re.compile(r"^\d+(?:\.\d+)?(?:-[a-z]+)+$")
# Generic upper-case words / index ETFs that identify nothing account-specific.
_SYMBOL_STOP = frozenset(
    {
        "ET",
        "UTC",
        "USD",
        "BUY",
        "SELL",
        "LONG",
        "SHORT",
        "OPEN",
        "HIGH",
        "LOW",
        "NONE",
        "TRUE",
        "FALSE",
        "NULL",
        "PAPER",
        "LIVE",
        "OK",
        "NA",
        "BMO",
        "AMC",
        "ORB",
        "ATR",
        "RSI",
        "EMA",
        "SMA",
        "VWAP",
        "RVOL",
        "FOMC",
        "CPI",
        "PPI",
        "GDP",
        "PCE",
        "SEC",
        "ETF",
        "IPO",
        "EPS",
        "API",
        "MCP",
        "SPY",
        "QQQ",
        "IWM",
        "VIX",
        "DIA",
        "NYSE",
        "AND",
        "OR",
        "NOT",
        "THE",
        "FOR",
        "IS",
        "ID",
        "IDS",
        "GAP",
        "BAR",
        "BARS",
    }
)


def _distinctive(token: str) -> str | None:
    """Normalised form of a token that can identify data (an id or a ticker), else None."""
    if _NUMERIC.match(token) or _ENUM.match(token) or _NUMBER_WORD.match(token):
        return None
    if _SYMBOL.match(token):
        return None if token in _SYMBOL_STOP else token  # tickers: case-sensitive
    if len(token) >= 6 and any(c.isdigit() for c in token) and any(c.isalpha() for c in token):
        return token.lower()  # ids: digits + letters
    return None


def text_tokens(text: Any) -> set[str]:
    return {d for t in _TOKEN.findall(str(text or "")) if (d := _distinctive(t)) is not None}


def _value_strings(value: Any, out: list[str], _depth: int = 0) -> None:
    """String values (never dict keys) of a JSON payload."""
    if _depth > 12:
        return
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _value_strings(v, out, _depth + 1)
    elif isinstance(value, list):
        for v in value:
            _value_strings(v, out, _depth + 1)


def _entry_tokens(entry: dict[str, Any]) -> set[str]:
    strings: list[str] = [str(entry.get("source_reference") or "")]
    _value_strings(entry.get("args"), strings)
    _value_strings(entry.get("payload"), strings)
    out: set[str] = set()
    for s_ in strings:
        out |= text_tokens(s_)
    return out


@dataclass
class RunExposure:
    """What non-public data an agent run has seen (its whole evidence ledger)."""

    read_non_public: bool
    forbidden_tokens: set[str]
    unverifiable: bool  # a non-public entry whose payload was not kept (fail closed)


async def _memory_exposed(run_id: str) -> bool:
    if not settings.AGENT_MEMORY_ENABLED:
        return False
    row = await AgentRunRepo(get_duck()).get(run_id)
    return not (row and row.get("requested_by") in settings.agent_public_principals)


async def run_exposure(run_id: str) -> RunExposure:
    rows = await ledger().list_for_run(run_id, include_payload=True)
    entries = {r["evidence_id"]: r for r in rows}
    public: list[dict[str, Any]] = []
    private: list[dict[str, Any]] = []
    for r in rows:
        (public if entry_is_public(r, entries) else private).append(r)
    pub_tokens: set[str] = set()
    for r in public:
        pub_tokens |= _entry_tokens(r)
    forbidden: set[str] = set()
    for r in private:
        forbidden |= _entry_tokens(r)
    # Hermes memory (agentic-first): a profile's memory is invisible to alt-agi, so a run not
    # begun by a public-profile principal (whose token reads public data only) counts as
    # having seen non-public data. No forbidden tokens are added (none are known).
    read_non_public = bool(private) or await _memory_exposed(run_id)
    return RunExposure(read_non_public, forbidden - pub_tokens, any(not r.get("payload_kept") for r in private))


def claim_texts(item: dict[str, Any]) -> list[str]:
    d = as_dict(item.get("details"))
    return [str(item.get("statement") or "")] + [str(d.get(f) or "") for f in DEFECT_FREE_TEXT_FIELDS[1:]]


def claim_text_leaks(item: dict[str, Any], exposure: RunExposure) -> set[str]:
    """Tokens of the claim's free text that appear only in the run's non-public evidence."""
    out: set[str] = set()
    for t in claim_texts(item):
        out |= text_tokens(t) & exposure.forbidden_tokens
    return out
