"""No-op justification for experiment-proposing skills (SkillSpec.no_op_rule="experiment_queue").

A research run that proposes nothing is accepted only when its OWN evidence ledger (entries
the MCP tools minted server-side — the agent cannot write or edit them) shows one of:

* ``create_experiment`` refused with ``queue_full`` (the server's agent queue cap);
* ``get_experiment_catalog`` / ``list_experiments`` read with ``queue.full == true``;
* ``get_experiment_catalog`` read with ``catalog == null`` (nothing is runnable);
* ``create_experiment`` answered ``duplicate`` (identical variant exists) — only together
  with a ``list_experiments`` read in the same run, so the agent must have looked at the
  past experiments before re-proposing one. The no-op's evidence names the existing
  experiment, so duplicate no-ops stay visible in the run ledger.
"""
from __future__ import annotations

from typing import Any


def _payload(entry: dict[str, Any]) -> dict[str, Any] | None:
    p = entry.get("payload")
    return p if isinstance(p, dict) and entry.get("payload_kept") else None


def _queue_full(p: dict[str, Any]) -> bool:
    q = p.get("queue")
    return isinstance(q, dict) and q.get("full") is True


async def experiment_queue_no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    from alt_agi.agent_tier.evidence import ledger  # noqa: PLC0415
    cited = list(dict.fromkeys(evidence_ids))
    entries = await ledger().get_many(cited)
    unknown = [i for i in cited if i not in entries or entries[i]["run_id"] != run_id]
    problems = [f"evidence ids {unknown} are not in this run's ledger"] if unknown else []
    own_cited = [entries[i] for i in cited if i not in unknown]
    run_rows = await ledger().list_for_run(run_id)
    read_experiments = any(r.get("tool") == "list_experiments" for r in run_rows)
    for e in own_cited:
        p = _payload(e)
        if p is None:
            continue
        tool = e.get("tool")
        if tool == "create_experiment" and p.get("outcome") == "queue_full":
            return problems
        if tool in ("get_experiment_catalog", "list_experiments") and _queue_full(p):
            return problems
        if tool == "get_experiment_catalog" and "catalog" in p and p["catalog"] is None:
            return problems
        if tool == "create_experiment" and p.get("outcome") == "duplicate" and read_experiments:
            return problems
    return problems + [
        "no-op not justified: cite the evidence_id of a create_experiment refusal (queue full, or a "
        "duplicate variant after reading list_experiments) or of a get_experiment_catalog / "
        "list_experiments read showing queue.full=true or catalog=null — otherwise propose one "
        "runnable variant"]
