"""Experiment loop use cases (split by use case; ``alt_agi.api.experiments`` is the router).

Experiment loop (docs/concepts/experiment-loop.md):

* ``PUT /v1/experiments/catalog`` (runner) / ``GET`` (read) — backtest parameter catalog.
* ``POST /v1/experiments`` — a ``variant`` (1-3 catalog overrides) is validated against the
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

from alt_agi.services.experiments.catalog import get_catalog, put_catalog
from alt_agi.services.experiments.claim import claim, claim_payload, forward_claim_payload
from alt_agi.services.experiments.common import (
    BACKTEST_CAVEATS,
    SERVER_FIELDS,
    promoter_principals,
    runner_principals,
)
from alt_agi.services.experiments.create import CreateOutcome, create_experiment
from alt_agi.services.experiments.promotions import (
    REVERT_MARKER,
    admin_reject,
    list_promotions,
    list_reversals,
    record_promotion_pr,
    record_promotion_status,
    record_reversal_pr,
    record_reversal_status,
)
from alt_agi.services.experiments.queries import ProofCard, get_experiment, list_experiments, proof_card
from alt_agi.services.experiments.results import add_experiment_result
from alt_agi.services.experiments.runner import RunnerOutcome, forward_transition, runner_failure, runner_result

__all__ = [
    "BACKTEST_CAVEATS",
    "REVERT_MARKER",
    "SERVER_FIELDS",
    "CreateOutcome",
    "ProofCard",
    "RunnerOutcome",
    "add_experiment_result",
    "admin_reject",
    "claim",
    "claim_payload",
    "create_experiment",
    "forward_claim_payload",
    "forward_transition",
    "get_catalog",
    "get_experiment",
    "list_experiments",
    "list_promotions",
    "list_reversals",
    "promoter_principals",
    "proof_card",
    "put_catalog",
    "record_promotion_pr",
    "record_promotion_status",
    "record_reversal_pr",
    "record_reversal_status",
    "runner_failure",
    "runner_principals",
    "runner_result",
]
