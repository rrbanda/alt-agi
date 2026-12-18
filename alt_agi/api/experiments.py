"""Experiment specification and result API — thin HTTP adapter over ``alt_agi.services.experiments``.

Experiment loop (docs/concepts/experiment-loop.md):

* ``PUT /v1/experiments/catalog`` (runner) / ``GET`` (read) — backtest parameter catalog.
* ``POST /v1/experiments`` — a ``variant`` (1–3 catalog overrides) is validated against the
  current catalog; runnable → QUEUED with a server-stamped, immutable evaluation plan;
  otherwise NOT_RUNNABLE with reasons (still stored). Identical variants are deduped;
  agent principals are capped (queue size, one runnable proposal per run).
* ``POST /v1/experiments/claim`` / ``{id}/runner-result`` / ``{id}/runner-failure``
  (runner) — FIFO claims (24 h expiry, 3 attempts); alt-agi computes the verdict from the
  posted per-arm metrics (never trusts a runner verdict). IMPROVED primary → automatic
  replication on a non-overlapping window → PROMOTABLE | NOT_REPLICATED.
* ``GET /v1/experiments/promotions`` (read), ``{id}/promotion-pr`` and
  ``{id}/promotion-status`` (promoter) — PROMOTABLE → PR_OPENED → MONITORING (merged;
  ``promoted_at``) | REJECTED. ``{id}/promotion`` (admin) — REJECTED override only.
* ``GET /v1/experiments/{id}/proof`` (read; ``?format=markdown`` for PR bodies) — the
  deterministic proof card (``alt_agi.analytics.proof_card``): identity, hypothesis (labelled
  unverified), the change, evidence quality, thresholds, per-phase / per-corner results,
  promotion, readiness and a pinnable content digest. Read-only, no LLM.
* v1.7 forward confirmation: FORWARD claims every EXPERIMENT_FORWARD_EVERY_DAYS trading days
  → FORWARD_CONFIRMED | REVERSAL_PROPOSED; ``GET /v1/experiments/reversals`` (read),
  ``{id}/reversal-pr`` and ``{id}/reversal-status`` (promoter) — REVERSAL_PR_OPENED →
  REVERTED (merged) | MONITORING (closed). Never merged by automation.

Verdicts, replication scheduling and promotion state are deterministic server logic;
the agent only proposes.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import JSONResponse, Response

from alt_agi.agent_tier.evidence import check_write, run_exposure
from alt_agi.api.auth import require_token
from alt_agi.services import experiments as exp_svc
from alt_agi.services.experiments import (  # re-exported: back-compat for callers/tests
    BACKTEST_CAVEATS,
    REVERT_MARKER,
    SERVER_FIELDS,
    forward_transition,
    promoter_principals,
    runner_principals,
)
from alt_agi.services.experiments.claim import forward_claim_payload as _forward_claim_payload

__all__ = [
    "BACKTEST_CAVEATS",
    "REVERT_MARKER",
    "SERVER_FIELDS",
    "_forward_claim_payload",
    "forward_transition",
    "promoter_principals",
    "router",
    "runner_principals",
]


async def _read_non_public(run_id: str) -> bool:
    """Did agent run ``run_id`` read non-public evidence? (proof-card hypothesis disclosure)"""
    return (await run_exposure(run_id)).read_non_public


router = APIRouter(prefix="/v1/experiments", tags=["experiments"])


@router.put("/catalog")
async def put_catalog(body: dict[str, Any], principal=Depends(require_token)) -> JSONResponse:
    out = await exp_svc.put_catalog(body, principal)
    return JSONResponse(status_code=201 if out["created"] else 200, content=out)


@router.get("/catalog")
async def get_catalog(_auth=Depends(require_token)) -> dict:
    """The current parameter catalog (``catalog: null`` when none is published yet — then
    no variant is runnable) and the agent queue state."""
    return await exp_svc.get_catalog()


@router.post("", status_code=201)
async def create_experiment(body: dict[str, Any], _auth=Depends(require_token)):
    outcome = await exp_svc.create_experiment(body, _auth, grounding=check_write)
    return JSONResponse(status_code=200, content=outcome.body) if outcome.duplicate else outcome.body


@router.post("/claim")
async def claim_experiment(body: dict[str, Any] | None = Body(default=None), principal=Depends(require_token)):
    """Optional body ``{"phases": [...]}``: the phases this runner can run. Absent →
    ["primary", "replication"] (runners predating v1.7). Only claims of a listed phase are
    handed out, so a forward window is never claimed (and never burns attempts) by a runner
    that cannot run it."""
    payload = await exp_svc.claim(body, principal)
    return Response(status_code=204) if payload is None else payload


@router.post("/{experiment_id}/runner-result", status_code=201)
async def runner_result(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)):
    outcome = await exp_svc.runner_result(experiment_id, body, principal)
    return outcome.payload if outcome.created else JSONResponse(status_code=200, content=outcome.payload)


@router.post("/{experiment_id}/runner-failure")
async def runner_failure(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)) -> dict:
    return await exp_svc.runner_failure(experiment_id, body, principal)


@router.get("/promotions")
async def list_promotions(_auth=Depends(require_token)) -> dict:
    """PROMOTABLE / PR_OPENED experiments with everything a promotion PR needs: the exact
    overrides, the catalog's current values, the plan, both results (per-arm metrics +
    verdicts) and the caveats."""
    return await exp_svc.list_promotions()


@router.get("/reversals")
async def list_reversals(_auth=Depends(require_token)) -> dict:
    """REVERSAL_PROPOSED / REVERSAL_PR_OPENED experiments (v1.7) with everything a revert PR
    needs: the promoted values to revert, the old values to restore, the promotion PR, the
    forward results that triggered it and the PR marker. The promoter opens the PR; nothing
    is ever merged by automation."""
    return await exp_svc.list_reversals()


@router.post("/{experiment_id}/promotion-pr")
async def record_promotion_pr(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)):
    out = await exp_svc.record_promotion_pr(experiment_id, body, principal)
    return JSONResponse(status_code=201 if out["created"] else 200, content=out)


@router.post("/{experiment_id}/promotion-status")
async def record_promotion_status(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)):
    return await exp_svc.record_promotion_status(experiment_id, body, principal)


@router.post("/{experiment_id}/reversal-pr")
async def record_reversal_pr(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)):
    """Promoter only: REVERSAL_PROPOSED → REVERSAL_PR_OPENED (the revert PR it opened)."""
    out = await exp_svc.record_reversal_pr(experiment_id, body, principal)
    return JSONResponse(status_code=201 if out["created"] else 200, content=out)


@router.post("/{experiment_id}/reversal-status")
async def record_reversal_status(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)):
    """Promoter only: revert PR merged → REVERTED; closed unmerged → MONITORING resumes."""
    return await exp_svc.record_reversal_status(experiment_id, body, principal)


@router.post("/{experiment_id}/promotion")
async def admin_promotion_override(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)) -> dict:
    """Admin override (admin scope, admin_audit_log): REJECTED only."""
    return await exp_svc.admin_reject(experiment_id, body, principal)


@router.post("/{experiment_id}/results", status_code=201)
async def add_experiment_result(experiment_id: str, body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    return await exp_svc.add_experiment_result(experiment_id, body, _auth, grounding=check_write)


@router.get("")
async def list_experiments(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    status: str | None = Query(
        None, description="Comma-separated lifecycle statuses (QUEUED, RUNNING, EVALUATED, PROMOTABLE, ...)"
    ),
    _auth=Depends(require_token),
) -> dict:
    return await exp_svc.list_experiments(limit=limit, offset=offset, status=status)


@router.get("/{experiment_id}/proof")
async def get_experiment_proof(
    experiment_id: str,
    format: str = Query("json", description="json (ExperimentProofCard) | markdown (PR body)"),
    _auth=Depends(require_token),
):
    """The experiment's proof card — read-only and deterministic (no LLM): stored lifecycle,
    plan, runner results (same visibility rule as GET /v1/experiments/{id}), the catalog of
    its version and the proposing run. Bounded: one experiment, its primary / replication
    and at most the latest 10 forward results. ``format=markdown`` renders the same card for
    a (public) PR body: server-computed fields only, proposer text only from a public-only
    run, the card digest included."""
    proof = await exp_svc.proof_card(experiment_id, format, _auth, read_non_public=_read_non_public)
    headers = {"X-Proof-Card-Digest": proof.digest}
    if proof.markdown is not None:
        return Response(content=proof.markdown, media_type="text/markdown; charset=utf-8", headers=headers)
    return JSONResponse(content=proof.card, headers=headers)


@router.get("/{experiment_id}")
async def get_experiment(experiment_id: str, _auth=Depends(require_token)) -> dict:
    return await exp_svc.get_experiment(experiment_id, _auth)
