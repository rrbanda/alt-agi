"""Evidence checks of the office kinds (spec 0007), on every agent / chief write and again at run
verification:

* ``OFFICE_BRIEF`` (chief-brief) cites at least one ``get_briefing`` read of this run for the run's
  session and no other read — the brief is the briefing narrated, nothing else.
* ``STAFF_REVIEW`` (staff-review) cites a ``get_role_scorecards`` read of this run.
* ``PRODUCT_PROPOSAL`` (product-discovery): ``product_proposal.grounded_in`` cites a
  ``get_product_signals`` read of this run (payload kept); every ``signal_record_ids`` entry is a record
  id of a group in those reads, and the success measure's ``signal`` (and ``key``, when given) is a
  signal (group key) of them. At most :data:`MAX_PROPOSALS_PER_RUN` proposals cite the same run.

The proposals ledger (``services/proposals.py``) keeps its own sync-time grounding on top.
"""

from __future__ import annotations

import json
from typing import Any

from alt_agi.agent_tier.evidence.entries import Entries, as_dict, ids
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.agent_records import AgentRecordQueries

MAX_PROPOSALS_PER_RUN = 3
BRIEF_TOOL, SCORECARD_TOOL, SIGNALS_TOOL = "get_briefing", "get_role_scorecards", "get_product_signals"


def signal_record_ids(payload: Any) -> set[str]:
    """Every record id of every group of a get_product_signals payload."""
    signals = as_dict(payload).get("signals")
    blocks = signals.values() if isinstance(signals, dict) else []
    return {
        str(i)
        for block in blocks
        if isinstance(block, dict)
        for group in block.get("groups") or []
        if isinstance(group, dict)
        for i in group.get("record_ids") or []
    }


def _briefing_session(entry: dict[str, Any]) -> Any:
    payload = entry.get("payload")
    if entry.get("payload_kept") and isinstance(payload, dict):
        return payload.get("session_date")
    return as_dict(entry.get("args")).get("session_date")


def brief_errors(own: Entries, cited: list[str], session_date: str | None) -> list[str]:
    """An OFFICE_BRIEF cites this run's get_briefing read(s) of the run's session and nothing else."""
    briefs = [i for i in cited if i in own and own[i].get("tool") == BRIEF_TOOL]
    on_session = [i for i in briefs if session_date and _briefing_session(own[i]) == session_date]
    errors = []
    if not on_session:
        errors.append(
            f"an OFFICE_BRIEF must cite this run's get_briefing read for session {session_date!r} — the brief "
            "narrates the office briefing"
        )
    others = [i for i in cited if i in own and i not in on_session]
    if others:
        tools = sorted({str(own[i].get("tool")) for i in others})
        errors.append(
            f"an OFFICE_BRIEF cites only this run's get_briefing read of session {session_date!r}, not {others} "
            f"({', '.join(tools)})"
        )
    return errors


def staff_review_errors(own: Entries, cited: list[str]) -> list[str]:
    if any(i in own and own[i].get("tool") == SCORECARD_TOOL for i in cited):
        return []
    return ["a STAFF_REVIEW must cite this run's get_role_scorecards read"]


def _signal_reads(proposal: dict[str, Any], own: Entries) -> list[dict[str, Any]]:
    return [
        own[i]["payload"]
        for i in ids(proposal.get("grounded_in"))
        if i in own
        and own[i].get("tool") == SIGNALS_TOOL
        and own[i].get("payload_kept")
        and isinstance(own[i].get("payload"), dict)
    ]


def _measure_errors(measure: dict[str, Any], reads: list[dict[str, Any]]) -> list[str]:
    signal, key = measure.get("signal"), measure.get("key")
    blocks = [as_dict(as_dict(r.get("signals")).get(str(signal))) for r in reads]
    blocks = [b for b in blocks if b]
    if not blocks:
        return [f"product_proposal.success_measure.signal {signal!r} is not in the cited get_product_signals read"]
    keys = {str(g.get("key")) for b in blocks for g in b.get("groups") or [] if isinstance(g, dict)}
    if key is not None and str(key) not in keys:
        return [
            f"product_proposal.success_measure.key {key!r} is not a group of signal {signal!r} in the cited "
            "get_product_signals read"
        ]
    return []


def proposal_content_errors(typed: dict[str, Any], own: Entries) -> list[str]:
    """The proposal's signal records and success measure come from a cited signals read of this run."""
    proposal = as_dict(typed.get("product_proposal"))
    reads = _signal_reads(proposal, own)
    if not reads:
        return [
            "product_proposal.grounded_in must cite this run's get_product_signals read (payload kept) — the "
            "signal records and the success measure come from it"
        ]
    known = set().union(*(signal_record_ids(r) for r in reads))
    errors = []
    missing = [i for i in ids(proposal.get("signal_record_ids")) if i not in known]
    if missing:
        errors.append(f"product_proposal.signal_record_ids {missing} are not in the cited get_product_signals read")
    return errors + _measure_errors(as_dict(proposal.get("success_measure")), reads)


async def proposal_cap_errors(run_id: str, intelligence_id: Any) -> list[str]:
    """At most MAX_PROPOSALS_PER_RUN PRODUCT_PROPOSALs cite one run (the record itself not counted)."""
    intel, _exps, _results = await AgentRecordQueries(get_duck()).grounding_records(run_id)
    others = 0
    for iid, _ev, typed, *_rest in intel:
        kind = as_dict(_load(typed)).get("analysis_kind")
        if kind == "PRODUCT_PROPOSAL" and iid != intelligence_id:
            others += 1
    if others >= MAX_PROPOSALS_PER_RUN:
        return [f"at most {MAX_PROPOSALS_PER_RUN} PRODUCT_PROPOSALs per run — this run already published {others}"]
    return []


def _load(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


async def office_kind_errors(body: dict[str, Any], own: Entries, run_id: str, session_date: str | None) -> list[str]:
    """The kind-specific evidence rules of OFFICE_BRIEF, STAFF_REVIEW and PRODUCT_PROPOSAL ([] otherwise).
    ``own``: the run's own ledger entries among the record's citations."""
    typed = as_dict(body.get("typed_output"))
    cited = [e["evidence_id"] for e in body.get("evidence") or [] if isinstance(e, dict) and e.get("evidence_id")]
    kind = typed.get("analysis_kind")
    if kind == "OFFICE_BRIEF":
        return brief_errors(own, cited, session_date)
    if kind == "STAFF_REVIEW":
        return staff_review_errors(own, cited)
    if kind == "PRODUCT_PROPOSAL":
        return proposal_content_errors(typed, own) + await proposal_cap_errors(run_id, body.get("intelligence_id"))
    return []
