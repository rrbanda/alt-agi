"""Evidence ledger access: the repository handle, server rendering of ledger entries and
the calc-input closure of a set of cited ids."""

from __future__ import annotations

from datetime import datetime, UTC
from typing import Any

from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.evidence_ledger import EvidenceLedgerRepo

Entries = dict[str, dict[str, Any]]

# Reads that show one record in full (an audit must have read every record it judges).
RECORD_READ_TOOLS = ("get_intelligence", "get_snapshot")
_CLOSURE_DEPTH = 5


def as_dict(value: Any) -> dict[str, Any]:
    """``value`` if it is a dict, else a new empty dict."""
    return value if isinstance(value, dict) else {}


def ids(value: Any) -> list[str]:
    """The string items of a list (anything else → [])."""
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def own_entries(entries: Entries, run_id: str) -> Entries:
    """The entries minted in ``run_id``."""
    return {k: v for k, v in entries.items() if v.get("run_id") == run_id}


def ledger() -> EvidenceLedgerRepo:
    return EvidenceLedgerRepo(get_duck())


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def as_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return None


def given_inputs(entry: dict[str, Any]) -> list[str]:
    return [str(i.get("name")) for i in entry.get("inputs") or [] if isinstance(i, dict) and i.get("from") == "given"]


def ref_inputs(entry: dict[str, Any]) -> list[Any]:
    """The ``ref`` of every recorded ``from=ref`` input of a ledger entry."""
    return [i.get("ref") for i in entry.get("inputs") or [] if isinstance(i, dict) and i.get("from") == "ref"]


def render_evidence(entry: dict[str, Any], as_of: datetime) -> dict[str, Any]:
    """An EvidenceEntry built from a ledger entry — never from agent text."""
    known = as_dt(entry.get("known_at")) or as_of
    data_ts = as_dt(entry.get("as_of")) or known
    observed = min(data_ts, as_of)
    available = min(max(known, observed), as_of)
    parts = [f"{entry['tool']} payload sha256:{entry['payload_sha256'][:16]}"]
    if entry.get("derived_from"):
        parts.append("derived from " + ", ".join(entry["derived_from"]))
    given = given_inputs(entry)
    if given:
        parts.append("AGENT-GIVEN inputs (not derived): " + ", ".join(given))
    return {
        "evidence_id": entry["evidence_id"],
        "source": entry["source"],
        "source_reference": entry["source_reference"],
        "observed_at": iso(observed),
        "available_at": iso(available),
        "description": "; ".join(parts)[:1000],
        "content_digest": f"sha256:{entry['payload_sha256']}",
    }


def _missing_refs(entries: Entries) -> list[str]:
    missing = [r for e in entries.values() for r in ref_inputs(e) if r not in entries]
    return [m for m in missing if isinstance(m, str)]


async def evidence_closure(cited: list[str]) -> Entries:
    """Ledger entries for ``cited`` plus the entries their calc inputs reference."""
    entries = await ledger().get_many(list(dict.fromkeys(cited)))
    for _ in range(_CLOSURE_DEPTH):
        missing = _missing_refs(entries)
        if not missing:
            break
        entries.update(await ledger().get_many(missing))
    return entries
