"""Evidence-ledger recording of agent reads.

During an active run every read tool result is recorded in the run's evidence ledger
under a server-minted id that is returned with the result — the only ids publish tools
accept. Reads outside a run, or by a principal that is not the run's agent principal,
are never recorded (``run`` is None): a dashboard or researcher token reading during a
run gets no evidence id it (or the agent) could cite.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Any

from alt_agi.agent_tier.evidence import ledger
from alt_agi.agent_tier.refs import InputRef, RefError, resolve_inputs
from alt_agi.agent_tier.scope import AgentToolRefused
from alt_agi.agent_tier.state import ActiveRun


def parse_ts(value: datetime | str | None) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return None


def query_ref(prefix: str, params: dict[str, Any]) -> str:
    parts = [f"{k}={v}" for k, v in sorted(params.items()) if v not in (None, "")]
    return f"{prefix}?{'&'.join(parts)}"


@dataclass(frozen=True)
class ReadEvidence:
    """How one read result is recorded: tool + args, source and reference, data /
    knowledge times, the records it derives from and its resolved inputs."""

    tool: str
    args: dict[str, Any]
    source: str
    source_reference: str
    as_of: datetime | str | None = None
    known_at: datetime | str | None = None
    derived_from: list[str] | None = None
    inputs: list[dict[str, Any]] | None = None


def _with_evidence_id(payload: Any, entry: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload) if isinstance(payload, dict) else {"data": payload}
    out["evidence_id"] = entry["evidence_id"]
    out["evidence_payload_sha256"] = entry["payload_sha256"]
    if not entry["payload_kept"]:
        # Over a ledger cap: the data is still returned, but only its digest was recorded.
        out["evidence_payload_kept"] = False
        out["evidence_note"] = (
            f"{entry['drop_reason']}. This evidence id can be cited but not "
            "referenced by path in calc / analytics inputs."
        )
    return out


async def record_read(run: ActiveRun | None, read: ReadEvidence, payload: Any) -> Any:
    """Record a read result in ``run``'s ledger and return it with its evidence id
    (``payload`` unchanged when there is no run to record into)."""
    if run is None:
        return payload
    entry = await ledger().record(
        run_id=run.run_id,
        tool=read.tool,
        args=read.args,
        payload=payload,
        source=read.source,
        source_reference=read.source_reference,
        as_of=parse_ts(read.as_of),
        known_at=parse_ts(read.known_at) or datetime.now(UTC),
        derived_from=[d for d in (read.derived_from or []) if d],
        inputs=read.inputs,
    )
    return _with_evidence_id(payload, entry)


async def resolve_refs(run: ActiveRun | None, named: dict[str, InputRef | None]) -> tuple[dict, list[dict], list[str]]:
    """Resolve evidence references against ``run``'s ledger. Ids minted after the call
    started (same-step results) are refused; with no run every reference is refused."""
    run_id, floor = (None, 0) if run is None else (run.run_id, await ledger().max_seq(run.run_id))
    try:
        return await resolve_inputs(named, run_id=run_id, floor_seq=floor)
    except RefError as exc:
        raise AgentToolRefused(f"input reference refused: {exc}") from None
