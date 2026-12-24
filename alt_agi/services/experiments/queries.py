"""Experiment reads: list, one experiment, and the deterministic proof card."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Any
from urllib.parse import quote

from alt_agi.analytics.proof_card import build_card, forward_result_ids, render_markdown
from alt_agi.config import settings
from alt_agi.contracts.errors import NotFound, ValidationFailed
from alt_agi.contracts.experiments import ExperimentStatus
from alt_agi.services.agent_runs import COPILOT_SKILLS, COPILOT_TRIGGER
from alt_agi.services.experiments.common import BACKTEST_CAVEATS, loop, repo, result_visible
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck

STATUS_VALUES = frozenset(s.value for s in ExperimentStatus)
PROOF_FORMATS = ("json", "markdown")


async def list_experiments(*, limit: int, offset: int, status: str | None) -> dict[str, Any]:
    statuses = [s.strip().upper() for s in status.split(",") if s.strip()] if status else None
    bad = [s for s in statuses or [] if s not in STATUS_VALUES]
    if bad:
        raise ValidationFailed(detail=f"unknown status {bad}; one of {sorted(STATUS_VALUES)}")
    exp_loop = loop()
    rows = await exp_loop.list(statuses=statuses, limit=limit, offset=offset)
    return {"items": rows, "count": len(rows), "queue": await exp_loop.queue_state(settings.EXPERIMENT_MAX_QUEUED)}


async def get_experiment(experiment_id: str, principal: Any) -> dict[str, Any]:
    spec = await loop().get(experiment_id)
    if spec is None:
        raise NotFound(detail=f"Experiment {experiment_id!r} not found")
    results = [r for r in await repo().list_results(experiment_id) if result_visible(principal, r.get("source_type"))]
    if _hides_replication(principal, spec):
        results = [r for r in results if _phase(r) != "replication"]
    return {"spec": spec, "results": results}


# The outcome has passed to people (a PR, a merge, a rejection, forward monitoring): the agent can no longer
# iterate on this holdout, so its details may be shown.
_DECIDED = frozenset(
    {
        "PR_OPENED",
        "PROMOTED",
        "REJECTED",
        "MONITORING",
        "FORWARD_CONFIRMED",
        "REVERSAL_PROPOSED",
        "REVERSAL_PR_OPENED",
        "REVERTED",
    }
)


def _phase(result: dict[str, Any]) -> str | None:
    """A stored result's phase: in its ``result`` document (ExperimentResult), or at the top level."""
    for doc in (result.get("result"), result.get("typed_output"), result):
        if isinstance(doc, dict) and doc.get("phase"):
            return str(doc["phase"])
    return None


def _hides_replication(principal: Any, spec: dict[str, Any]) -> bool:
    """Spec 0021: until people have decided the outcome, an agent sees an experiment's replication verdict,
    never its per-arm results (it would iterate on the holdout)."""
    from alt_agi.services.provenance import is_agent_principal  # noqa: PLC0415

    return is_agent_principal(getattr(principal, "name", None)) and str(spec.get("status")) not in _DECIDED


async def _proposing_run(run_id: str | None) -> dict[str, Any] | None:
    if not run_id:
        return None
    return await AgentRunRepo(get_duck()).get(run_id)


ReadNonPublic = Callable[[str], Awaitable[bool]]


async def hypothesis_disclosure(
    card: dict[str, Any], run: dict[str, Any] | None = None, read_non_public: ReadNonPublic | None = None
) -> tuple[bool, str]:
    """(show the hypothesis in markdown?, withheld line). The markdown goes into PUBLIC PR
    bodies: the proposer's free text is shown only when the proposing agent run read no
    non-public evidence (``read_non_public(run_id)`` — the agent tier's ledger exposure,
    injected by the interface). Fail closed: no run id, an unknown run, a copilot run (its
    untrusted_user_request text is an operator's private request), a run that read account
    data, or no exposure check → withheld (the JSON card, authenticated, keeps it)."""

    exp_id = quote(str(card["identity"]["experiment_id"]), safe="")
    tail = f"; full text: GET /v1/experiments/{exp_id}/proof (authenticated)"
    proposer = card["identity"]["proposer"]
    if not proposer["producer_run_id"]:
        return False, "Agent rationale withheld (no proposing agent run is recorded)" + tail
    if not proposer["run_found"]:
        return False, "Agent rationale withheld (the proposing run is unknown)" + tail
    if (
        (run or {}).get("trigger") == COPILOT_TRIGGER
        or (run or {}).get("skill") in COPILOT_SKILLS
        or proposer.get("skill") in COPILOT_SKILLS
    ):
        return False, "Agent rationale withheld (proposed by a copilot run from a private request)" + tail
    if read_non_public is None or await read_non_public(proposer["producer_run_id"]):
        return False, "Agent rationale withheld (the proposing run read account data)" + tail
    return True, ""


@dataclass(frozen=True)
class ProofCard:
    """A rendered proof card: ``markdown`` is None for the JSON format."""

    card: dict[str, Any]
    digest: str
    markdown: str | None = None


async def proof_card(
    experiment_id: str, fmt: str, principal: Any, read_non_public: ReadNonPublic | None = None
) -> ProofCard:
    if fmt not in PROOF_FORMATS:
        raise ValidationFailed(detail=f"format must be one of {list(PROOF_FORMATS)}")
    exp_loop = loop()
    exp = await exp_loop.get(experiment_id)
    if exp is None:
        raise NotFound(detail=f"Experiment {experiment_id!r} not found")
    rep_id = None if _hides_replication(principal, exp) else exp.get("replication_result_id")
    ids = [exp.get("primary_result_id"), rep_id, *forward_result_ids(exp)]
    results = {
        rid: r
        for rid, r in (await exp_loop.results([i for i in ids if i])).items()
        if result_visible(principal, r.get("source_type")) and r.get("experiment_id") == experiment_id
    }
    catalog = await exp_loop.catalog_by_version(exp["catalog_version"]) if exp.get("catalog_version") else None
    run = await _proposing_run(exp.get("producer_run_id") or (exp.get("spec") or {}).get("producer_run_id"))
    card = build_card(exp, results, catalog, run, caveats=BACKTEST_CAVEATS, generated_at=datetime.now(UTC).isoformat())
    digest = card["provenance"]["content_digest"]
    if fmt != "markdown":
        return ProofCard(card, digest)
    show, withheld = await hypothesis_disclosure(card, run, read_non_public)
    return ProofCard(card, digest, render_markdown(card, show_hypothesis=show, withheld_reason=withheld))
