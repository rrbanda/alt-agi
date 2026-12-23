"""Strategy Lab runs (spec 0017): what verifies them and when a scheduled one may be a no-op.

A lab run's expected output is the lab record it wrote (``lab-idea:``, ``lab-research:``,
``lab-spec:``, ``lab-report:``), attributed by the server to the run that was active for the caller.
The scheduled skills have a named no-op: ``strategy-research`` when this run's
``list_lab_ideas(state=RESEARCHING)`` read returned no idea, ``strategy-report`` when its
``list_lab_pending_reports`` read returned none.
"""

from __future__ import annotations

from typing import Any

LAB_SKILLS = frozenset({"strategy-intake", "strategy-research", "strategy-spec", "strategy-report"})
NO_LAB_RESEARCH = "no_lab_research_waiting"
NO_LAB_REPORTS = "no_lab_reports_due"


async def lab_records(skill: str | None, run_id: str) -> list[str]:
    if skill not in LAB_SKILLS:
        return []
    from alt_agi.services.lab import records_for_run  # noqa: PLC0415

    return await records_for_run(run_id)


def _empty_read(entry: dict[str, Any], tool: str, args: dict[str, Any]) -> bool:
    payload = entry.get("payload")
    a = entry.get("args")
    if not isinstance(a, dict):
        a = {}
    if entry.get("tool") != tool or not isinstance(payload, dict) or not entry.get("payload_kept"):
        return False
    if any(a.get(k) != v for k, v in args.items()):
        return False
    return payload.get("count") == 0


async def _cited_empty(run_id: str, evidence_ids: list[str], tool: str, args: dict[str, Any], what: str) -> list[str]:
    from alt_agi.agent_tier.evidence import ledger  # noqa: PLC0415
    from alt_agi.agent_tier.verification import _own_entries  # noqa: PLC0415

    own, problems = await _own_entries(ledger(), run_id, evidence_ids)
    if not any(_empty_read(e, tool, args) for e in own):
        problems.append(f"cite this run's {tool} read showing {what}")
    return problems


async def no_lab_research_no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    return await _cited_empty(
        run_id,
        evidence_ids,
        "list_lab_ideas",
        {"state": "RESEARCHING"},
        "no idea waiting for research (state=RESEARCHING, count 0)",
    )


async def no_lab_reports_no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    return await _cited_empty(run_id, evidence_ids, "list_lab_pending_reports", {}, "no report due (count 0)")
