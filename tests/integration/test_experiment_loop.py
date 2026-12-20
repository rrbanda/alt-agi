"""Experiment loop (alt-agi side): catalog → proposal (REST / MCP as hermes in an active
run) → QUEUED → runner claim → runner-result → server verdict → automatic replication →
PROMOTABLE → promotions list → promoter PR → merged. Plus authz, guards and negative paths."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from alt_agi.agent_tier import service
from alt_agi.config import settings
from alt_agi.contracts.core import ExperimentResult, ExperimentSpecification
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.experiments_eval import OUTCOME_KEYS, experiment_outcome_counts
from tests.fixtures.experiment_arms import arm
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    _activate,
    _challenge_body,
    _challenge_tool,
    _gateway_up,
    _ledger_entry,
    client,
    db,
    mcp_session,
)

HERMES_TOK = "hermes-token-0123456789abcdef"
RESEARCH_TOK = "research-token-0123456789abcdef"
READ_TOK = "dashboard-token-0123456789abcdef"
ADMIN_TOK = "operator-token-0123456789abcdef"
PIPE_TOK = "pipeline-token-0123456789abcdef"
RUNNER_TOK = "runner-token-0123456789abcdef"
PROMOTER_TOK = "promoter-token-0123456789abcdef"
TOKENS = json.dumps([
    {"name": "hermes", "token": HERMES_TOK, "scopes": ["write"], "environments": ["paper"]},
    {"name": "researcher", "token": RESEARCH_TOK, "scopes": ["write"]},
    {"name": "dashboard", "token": READ_TOK, "scopes": ["read"]},
    {"name": "operator", "token": ADMIN_TOK, "scopes": ["admin"]},
    {"name": "pipeline", "token": PIPE_TOK, "scopes": ["write"]},
    {"name": "experiment-runner", "token": RUNNER_TOK, "scopes": ["write"]},
    {"name": "experiment-promoter", "token": PROMOTER_TOK, "scopes": ["write"]},
])


def H(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(autouse=True)
def auth_on(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "API_TOKENS", TOKENS)
    monkeypatch.setattr(settings, "API_TOKEN", "")
    monkeypatch.setattr(settings, "DETERMINISTIC_PRODUCERS", "pipeline")
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes")
    monkeypatch.setattr(settings, "AGENT_URL", "http://hermes.test:8642")
    monkeypatch.setattr(settings, "AGENT_API_KEY", "k")
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "")
    monkeypatch.setattr(settings, "MCP_ENABLED", True)
    from alt_agi.api import ratelimit
    ratelimit.reset()
    service.state().active = None
    service.state().ledger_owner = None
    yield
    service.state().active = None
    service.state().ledger_owner = None


CATALOG = {
    "catalog_version": "sha256-cat-0001", "engine": "alt-backend backtest", "base_preset": "production",
    "engine_ref": "0123456789abcdef0123456789abcdef01234567", "data_window": {"start": "2016-01-04", "end": "2023-02-28"},
    "params": [
        {"name": "rvol_min", "type": "float", "current": 1.0, "min": 0.5, "max": 5.0,
         "description": "minimum relative volume"},
        {"name": "dead_zone", "type": "time_range|null", "current": ["10:00", "10:30"],
         "min": "09:30", "max": "15:30", "max_minutes": 90},
        {"name": "entry_mode", "type": "enum", "current": "production_confirm_limit",
         "choices": ["production_confirm_limit", "market_on_break"]},
    ],
    "not_backtestable": ["max_names_per_sector", "alt-agi regime factors"],
    "fidelity": {"status": "matched", "gaps": []},
}
PARTIAL = {"status": "partial", "gaps": ["entries modelled as stops at the OR boundary (live: confirm-limit)",
                                         "rs_filter / range_filter not applied in the engine"]}


def _exp(exp_id: str, variant: dict | None = None, **over) -> dict:
    body = {"experiment_id": exp_id, "hypothesis": "Higher RVOL floor improves expectancy",
            "baseline_strategy_id": "ALT-ORB-01", "created_at": "2026-12-16T21:00:00Z"}
    if variant is not None:
        body["variant"] = variant
    body.update(over)
    return body


ENGINE = "0123456789abcdef0123456789abcdef01234567"
BASELINE_DIGEST = "b" * 64
ENGINE_DIGEST = "e" * 64


_SAME = object()


def _result(claim: dict, *, base=0.05, var=0.10, n=5000, n_oos=1500, optimistic=_SAME, **over) -> dict:
    """Runner result. v1.5: ``modes`` defaults to both ambiguity readings equal to ``arms``
    (robust); ``optimistic`` overrides that mode's arms; ``modes=None`` omits modes."""
    dates = claim["trading_dates"]
    ins, oos = dates["in_sample"], dates["out_of_sample"]
    body = _base_result(claim, ins, oos, base, var, n, n_oos)
    body.update(over)
    if "modes" not in over:
        body["modes"] = {"conservative": body["arms"],
                         "optimistic": body["arms"] if optimistic is _SAME else optimistic}
    elif over["modes"] is None:
        body.pop("modes")
    return body


def _base_result(claim, ins, oos, base, var, n, n_oos) -> dict:
    body = {"claim_id": claim["claim_id"], "engine_ref": ENGINE, "engine_digest": ENGINE_DIGEST,
            "catalog_version": claim["catalog_version"],
            "baseline_config_hash": "cfg-base", "variant_config_hash": "cfg-var",
            "baseline_digest": BASELINE_DIGEST,
            "arms": {"baseline": arm(ins, oos, n, n_oos, is_exp=base, oos_exp=base, pattern=0),
                     "variant": arm(ins, oos, n, n_oos, is_exp=var, oos_exp=var, pattern=1)},
            "runtime_seconds": 1234.5, "label": "BAR_MODELED", "notes": ["fixture"]}
    return body


async def _publish_catalog(client, catalog=CATALOG):  # noqa: F811
    r = await client.put("/v1/experiments/catalog", json=catalog, headers=H(RUNNER_TOK))
    assert r.status_code in (200, 201), r.text
    return r


async def _claim(client, phases: list[str] | None = None):  # noqa: F811
    kw = {"json": {"phases": phases}} if phases is not None else {}
    r = await client.post("/v1/experiments/claim", headers=H(RUNNER_TOK), **kw)
    assert r.status_code in (200, 204), r.text
    return r.json() if r.status_code == 200 else None


# ── catalog ──────────────────────────────────────────────────────────────────

async def test_catalog_put_get_idempotent_versioned(client):  # noqa: F811
    r = await client.get("/v1/experiments/catalog", headers=H(READ_TOK))
    assert r.status_code == 200 and r.json()["catalog"] is None
    assert (await _publish_catalog(client)).status_code == 201
    assert (await _publish_catalog(client)).status_code == 200        # same body → idempotent
    # same version, new engine_ref (params unchanged) → new row, still that version
    assert (await _publish_catalog(client, {**CATALOG, "engine_ref": "def5678"})).status_code == 201
    # same version, different params → 409
    changed = {**CATALOG, "params": [{**CATALOG["params"][0], "current": 1.5}, *CATALOG["params"][1:]]}
    r = await client.put("/v1/experiments/catalog", json=changed, headers=H(RUNNER_TOK))
    assert r.status_code == 409
    got = (await client.get("/v1/experiments/catalog", headers=H(HERMES_TOK))).json()
    assert got["catalog_version"] == "sha256-cat-0001" and got["catalog"]["engine_ref"] == "def5678"
    assert got["queue"] == {"active": 0, "max_queued": 3, "full": False}
    # re-publishing an older body makes it the latest again
    await _publish_catalog(client)
    got = (await client.get("/v1/experiments/catalog", headers=H(READ_TOK))).json()
    assert got["catalog"]["engine_ref"] == ENGINE


@pytest.mark.parametrize("tok", [HERMES_TOK, RESEARCH_TOK, ADMIN_TOK, PIPE_TOK, PROMOTER_TOK])
async def test_runner_endpoints_are_runner_only(client, tok):  # noqa: F811
    r = await client.put("/v1/experiments/catalog", json=CATALOG, headers=H(tok))
    assert r.status_code == 403
    assert (await client.post("/v1/experiments/claim", headers=H(tok))).status_code == 403
    r = await client.post("/v1/experiments/x/runner-result", json={}, headers=H(tok))
    assert r.status_code == 403
    r = await client.post("/v1/experiments/x/runner-failure", json={"claim_id": "c", "error": "e"}, headers=H(tok))
    assert r.status_code == 403


async def test_read_scope_cannot_use_runner_endpoints(client):  # noqa: F811
    r = await client.put("/v1/experiments/catalog", json=CATALOG, headers=H(READ_TOK))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "INSUFFICIENT_SCOPE"


async def test_runner_that_is_also_agent_or_deterministic_is_refused(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "DETERMINISTIC_PRODUCERS", "pipeline,experiment-runner")
    r = await client.put("/v1/experiments/catalog", json=CATALOG, headers=H(RUNNER_TOK))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "ROLE_CONFLICT"
    from alt_agi.main import _experiment_role_problems
    assert _experiment_role_problems()


def test_issue_filer_that_is_also_agent_is_a_role_problem(monkeypatch):
    from alt_agi.main import _experiment_role_problems
    assert not any("ISSUE_FILER" in p for p in _experiment_role_problems())
    monkeypatch.setattr(settings, "ISSUE_FILER_PRINCIPALS", "issue-filer,hermes")
    assert any("ALT_AGI_ISSUE_FILER_PRINCIPALS ['hermes']" in p for p in _experiment_role_problems())


async def test_runner_cannot_write_operational_outputs(client):  # noqa: F811
    from tests.integration.test_data_integrity import _intel
    r = await client.post("/v1/intelligence", json=_intel("op-by-runner"), headers=H(RUNNER_TOK))
    assert r.status_code == 403


async def test_invalid_catalog_422(client):  # noqa: F811
    bad = {**CATALOG, "params": [{"name": "rvol_min", "type": "float", "current": 9.0, "max": 5.0}]}
    assert (await client.put("/v1/experiments/catalog", json=bad, headers=H(RUNNER_TOK))).status_code == 422
    bad = {**CATALOG, "data_window": {"start": "2023-01-01", "end": "2016-01-01"}}
    assert (await client.put("/v1/experiments/catalog", json=bad, headers=H(RUNNER_TOK))).status_code == 422


# ── create / validation ──────────────────────────────────────────────────────

async def test_no_catalog_variant_is_not_runnable(client):  # noqa: F811
    r = await client.post("/v1/experiments", json=_exp("e-nocat", {"overrides": {"rvol_min": 1.5}}),
                          headers=H(RESEARCH_TOK))
    assert r.status_code == 201 and r.json()["status"] == "NOT_RUNNABLE"
    assert "no catalog published" in r.json()["status_reasons"][0]


async def test_free_text_and_invalid_variants_stored_not_runnable(client):  # noqa: F811
    await _publish_catalog(client)
    r = await client.post("/v1/experiments", json=_exp("e-free"), headers=H(RESEARCH_TOK))
    assert r.json()["status"] == "NOT_RUNNABLE"
    r = await client.post("/v1/experiments", json=_exp("e-bad", {"overrides": {"rvol_min": 9.0, "nope": 1}}),
                          headers=H(RESEARCH_TOK))
    body = r.json()
    assert r.status_code == 201 and body["status"] == "NOT_RUNNABLE"
    assert any("above max" in x for x in body["status_reasons"])
    assert any("not a catalog parameter" in x for x in body["status_reasons"])
    stored = (await client.get("/v1/experiments/e-bad", headers=H(READ_TOK))).json()["spec"]
    assert stored["status"] == "NOT_RUNNABLE" and stored["evaluation_plan"] is None
    # malformed variant shape → 422 (not stored)
    r = await client.post("/v1/experiments", json=_exp("e-shape", {"overrides": {}, "extra": 1}),
                          headers=H(RESEARCH_TOK))
    assert r.status_code == 422


@pytest.mark.parametrize("field, value", [("evaluation_plan", {}), ("verdict", "IMPROVED"),
                                          ("status", "QUEUED"), ("pr_url", "x")])
async def test_client_cannot_set_server_fields(client, field, value):  # noqa: F811
    r = await client.post("/v1/experiments", json=_exp("e-srv", **{field: value}), headers=H(RESEARCH_TOK))
    assert r.status_code == 422 and "server-assigned" in r.text


async def test_valid_variant_queued_with_stamped_plan(client):  # noqa: F811
    await _publish_catalog(client)
    r = await client.post("/v1/experiments", json=_exp("e-ok", {"overrides": {"rvol_min": 1.5}}),
                          headers=H(RESEARCH_TOK))
    body = r.json()
    assert r.status_code == 201 and body["status"] == "QUEUED"
    assert body["variant"]["catalog_version"] == "sha256-cat-0001"   # stamped
    plan = body["evaluation_plan"]
    assert plan["thresholds"]["min_trades"] == 1000 and plan["replication"]["end"] < plan["primary"]["start"]
    # typed contracts accept the stored spec
    spec = (await client.get("/v1/experiments/e-ok", headers=H(READ_TOK))).json()["spec"]
    ExperimentSpecification.model_validate({
        **spec["spec"], "baseline_strategy_version": "", "baseline_config_digest": "", "observed_problem": "x",
        "supporting_evidence": [], "proposed_change": "x", "expected_mechanism": "x", "required_datasets": [],
        "evaluation_metrics": [], "evaluation_periods": [], "transaction_cost_assumptions": "x",
        "acceptance_criteria": [], "out_of_sample_methodology": "x",
        "variant": spec["variant"], "evaluation_plan": spec["evaluation_plan"]})
    # a wrong catalog_version → NOT_RUNNABLE
    r = await client.post("/v1/experiments", json=_exp("e-old", {"overrides": {"rvol_min": 2.0},
                                                                 "catalog_version": "older"}),
                          headers=H(RESEARCH_TOK))
    assert r.json()["status"] == "NOT_RUNNABLE"
    # status filter
    items = (await client.get("/v1/experiments", params={"status": "QUEUED"}, headers=H(READ_TOK))).json()
    assert [i["experiment_id"] for i in items["items"]] == ["e-ok"] and items["queue"]["active"] == 1
    assert (await client.get("/v1/experiments", params={"status": "BOGUS"}, headers=H(READ_TOK))).status_code == 422


async def test_identical_variant_is_deduplicated(client):  # noqa: F811
    await _publish_catalog(client)
    assert (await client.post("/v1/experiments", json=_exp("e-1", {"overrides": {"rvol_min": 1.5}}),
                              headers=H(RESEARCH_TOK))).status_code == 201
    r = await client.post("/v1/experiments", json=_exp("e-2", {"overrides": {"rvol_min": 1.50},
                                                               "catalog_version": "sha256-cat-0001"}),
                          headers=H(RESEARCH_TOK))
    assert r.status_code == 200
    assert r.json()["duplicate"] is True and r.json()["experiment_id"] == "e-1" and not r.json()["created"]
    assert (await client.get("/v1/experiments/e-2", headers=H(READ_TOK))).status_code == 404
    # idempotent replay of the original id still says exists
    r = await client.post("/v1/experiments", json=_exp("e-1", {"overrides": {"rvol_min": 1.5}}),
                          headers=H(RESEARCH_TOK))
    assert r.json()["created"] is False and r.json()["experiment_id"] == "e-1"


# ── agent guards ─────────────────────────────────────────────────────────────

async def _agent_body(exp_id: str, run_id: str, variant: dict) -> dict:
    entry = await _ledger_entry(run_id)
    return _exp(exp_id, variant, model_id="agent:hermes-agent", producer_run_id=run_id,
                supporting_evidence=[entry["evidence_id"]], **_challenge_body(entry["evidence_id"]))


async def test_agent_cannot_set_server_fields_even_in_run(client):  # noqa: F811
    await _publish_catalog(client)
    run_id = await _activate(skill="strategy-optimization")
    body = await _agent_body("e-a", run_id, {"overrides": {"rvol_min": 1.5}})
    r = await client.post("/v1/experiments", json={**body, "evaluation_plan": {"thresholds": {}}},
                          headers=H(HERMES_TOK))
    assert r.status_code == 422


async def test_agent_queue_cap_and_one_per_run(client, monkeypatch):  # noqa: F811
    await _publish_catalog(client)
    monkeypatch.setattr(settings, "EXPERIMENT_MAX_QUEUED", 2)
    for i, v in enumerate((1.5, 2.0)):
        r = await client.post("/v1/experiments", json=_exp(f"e-r{i}", {"overrides": {"rvol_min": v}}),
                              headers=H(RESEARCH_TOK))
        assert r.json()["status"] == "QUEUED"
    run_id = await _activate(skill="strategy-optimization")
    body = await _agent_body("e-a1", run_id, {"overrides": {"rvol_min": 3.0}})
    r = await client.post("/v1/experiments", json=body, headers=H(HERMES_TOK))
    assert r.status_code == 409 and r.json()["detail"]["error"] == "EXPERIMENT_QUEUE_FULL"
    # non-agent principals are not capped
    r = await client.post("/v1/experiments", json=_exp("e-r9", {"overrides": {"rvol_min": 4.0}}),
                          headers=H(RESEARCH_TOK))
    assert r.json()["status"] == "QUEUED"
    # with room: one runnable proposal per run
    monkeypatch.setattr(settings, "EXPERIMENT_MAX_QUEUED", 10)
    assert (await client.post("/v1/experiments", json=body, headers=H(HERMES_TOK))).status_code == 201
    body2 = await _agent_body("e-a2", run_id, {"overrides": {"rvol_min": 3.5}})
    r = await client.post("/v1/experiments", json=body2, headers=H(HERMES_TOK))
    assert r.status_code == 409 and r.json()["detail"]["error"] == "EXPERIMENT_RUN_LIMIT"


# ── runner lifecycle ─────────────────────────────────────────────────────────

async def test_claim_fifo_result_verdict_and_conflicts(client):  # noqa: F811
    assert await _claim(client) is None                                 # 204 on empty queue
    await _publish_catalog(client)
    for i, v in enumerate((1.5, 2.0)):
        await client.post("/v1/experiments", json=_exp(f"e-f{i}", {"overrides": {"rvol_min": v}}),
                          headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    assert claim["experiment"]["experiment_id"] == "e-f0" and claim["phase"] == "primary"
    assert claim["window"]["start"] == "2020-03-02" and claim["attempt"] == 1
    assert claim["variant"]["overrides"] == {"rvol_min": 1.5}
    # wrong claim id / catalog version / phase
    r = await client.post("/v1/experiments/e-f0/runner-result", json=_result({**claim, "claim_id": "bogus"}),
                          headers=H(RUNNER_TOK))
    assert r.status_code == 409
    r = await client.post("/v1/experiments/e-f0/runner-result",
                          json=_result({**claim, "catalog_version": "other"}), headers=H(RUNNER_TOK))
    assert r.status_code == 422
    r = await client.post("/v1/experiments/e-f0/runner-result", json=_result(claim, phase="replication"),
                          headers=H(RUNNER_TOK))
    assert r.status_code == 422
    # a runner verdict is not accepted (extra field), non-finite metrics refused
    r = await client.post("/v1/experiments/e-f0/runner-result", json=_result(claim, verdict="IMPROVED"),
                          headers=H(RUNNER_TOK))
    assert r.status_code == 422
    # NO_EFFECT → EVALUATED (terminal), no replication
    r = await client.post("/v1/experiments/e-f0/runner-result", json=_result(claim, var=0.055),
                          headers=H(RUNNER_TOK))
    assert r.status_code == 201 and r.json()["verdict"] == "NO_EFFECT" and r.json()["status"] == "EVALUATED"
    # retried identical post → 200 exists; different content → 409
    r = await client.post("/v1/experiments/e-f0/runner-result", json=_result(claim, var=0.055),
                          headers=H(RUNNER_TOK))
    assert r.status_code == 200 and r.json()["created"] is False
    r = await client.post("/v1/experiments/e-f0/runner-result", json=_result(claim, var=0.2),
                          headers=H(RUNNER_TOK))
    assert r.status_code == 409
    got = (await client.get("/v1/experiments/e-f0", headers=H(READ_TOK))).json()
    res = got["results"][0]["result"]
    assert res["source_type"] == "HISTORICAL_REPLAY" and res["evaluation"]["verdict"] == "NO_EFFECT"
    ExperimentResult.model_validate({**res, "recorded_at": got["results"][0]["recorded_at"]})
    assert any("BAR_MODELED" in x for x in res["limitations"])
    # agents cannot fake runner result ids through the free-form results endpoint
    r = await client.post("/v1/experiments/e-f1/results", json={
        "result_id": "e-f1-primary", "source_type": "HISTORICAL_REPLAY"}, headers=H(RESEARCH_TOK))
    assert r.status_code == 422


async def test_full_lifecycle_replication_promotion(client):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-win", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    r = await client.post("/v1/experiments/e-win/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    assert r.json()["verdict"] == "IMPROVED" and r.json()["status"] == "QUEUED"
    rep = await _claim(client)
    assert rep["phase"] == "replication" and rep["window"]["end"] < claim["window"]["start"]
    assert rep["attempt"] == 1
    r = await client.post("/v1/experiments/e-win/runner-result", json=_result(rep, phase="replication"),
                          headers=H(RUNNER_TOK))
    assert r.json()["status"] == "PROMOTABLE"
    promos = (await client.get("/v1/experiments/promotions", headers=H(READ_TOK))).json()["items"]
    assert [p["experiment_id"] for p in promos] == ["e-win"]
    p = promos[0]
    assert p["variant"]["overrides"] == {"rvol_min": 1.5} and p["current_values"] == {"rvol_min": 1.0}
    assert p["primary_result"]["evaluation"]["verdict"] == "IMPROVED"
    assert p["replication_result"]["phase"] == "replication"
    # PR: promoter only; idempotent; different url → 409
    pr = "https://github.com/rrbanda/alt-backend/pull/42"
    for tok in (RUNNER_TOK, HERMES_TOK, ADMIN_TOK):
        assert (await client.post("/v1/experiments/e-win/promotion-pr", json={"pr_url": pr},
                                  headers=H(tok))).status_code == 403
    r = await client.post("/v1/experiments/e-win/promotion-pr", json={"pr_url": "http://evil/pull/1"},
                          headers=H(PROMOTER_TOK))
    assert r.status_code == 422
    assert (await client.post("/v1/experiments/e-win/promotion-pr", json={"pr_url": pr},
                              headers=H(PROMOTER_TOK))).status_code == 201
    assert (await client.post("/v1/experiments/e-win/promotion-pr", json={"pr_url": pr},
                              headers=H(PROMOTER_TOK))).status_code == 200
    assert (await client.post("/v1/experiments/e-win/promotion-pr", json={"pr_url": pr[:-2] + "43"},
                              headers=H(PROMOTER_TOK))).status_code == 409
    r = await client.post("/v1/experiments/e-win/promotion-status", json={"pr_url": pr, "state": "merged"},
                          headers=H(PROMOTER_TOK))
    assert r.json()["status"] == "MONITORING" and r.json()["promoted"] is True      # v1.7
    assert (await client.get("/v1/experiments/promotions", headers=H(READ_TOK))).json()["items"] == []
    counts = await experiment_outcome_counts(__import__("alt_agi.storage.duckdb_database",
                                                        fromlist=["get_duck"]).get_duck())
    assert set(counts) == set(OUTCOME_KEYS)
    assert counts["improved"] == 1 and counts["promotable"] == 1 and counts["pr_opened"] == 1
    assert counts["promoted"] == 1 and counts["evaluated"] == 1 and counts["proposed"] == 1


async def test_replication_failure_is_not_replicated(client):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-nr", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    await client.post("/v1/experiments/e-nr/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    rep = await _claim(client)
    r = await client.post("/v1/experiments/e-nr/runner-result", json=_result(rep, var=0.051),
                          headers=H(RUNNER_TOK))
    assert r.json()["verdict"] == "NO_EFFECT" and r.json()["status"] == "NOT_REPLICATED"
    r = await client.post("/v1/experiments/e-nr/promotion-pr",
                          json={"pr_url": "https://github.com/o/r/pull/1"}, headers=H(PROMOTER_TOK))
    assert r.status_code == 409


async def test_improved_without_replication_window_is_not_replicated(client):  # noqa: F811
    await _publish_catalog(client, {**CATALOG, "catalog_version": "sha256-short-01",
                                    "data_window": {"start": "2020-06-01", "end": "2023-02-28"}})
    await client.post("/v1/experiments", json=_exp("e-short", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    assert claim["experiment"]["evaluation_plan"]["replication"] is None
    r = await client.post("/v1/experiments/e-short/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    assert r.json()["status"] == "NOT_REPLICATED"


async def test_runner_failure_attempts_and_claim_expiry(client, db):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-fail", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    c1 = await _claim(client)
    r = await client.post("/v1/experiments/e-fail/runner-failure", json={"claim_id": c1["claim_id"],
                                                                        "error": "07:00 deadline"},
                          headers=H(RUNNER_TOK))
    assert r.json() == {"experiment_id": "e-fail", "status": "QUEUED", "attempts": 1}
    r = await client.post("/v1/experiments/e-fail/runner-failure", json={"claim_id": c1["claim_id"],
                                                                        "error": "again"}, headers=H(RUNNER_TOK))
    assert r.status_code == 409                                          # stale claim
    c2 = await _claim(client)
    assert c2["attempt"] == 2
    # expire the claim (24h TTL) → back to QUEUED with attempts 2
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    await db.run_async(lambda: db._db.execute(
        "UPDATE experiment_lifecycle SET claim_expires_at=? WHERE experiment_id='e-fail'", [past]))
    c3 = await _claim(client)
    assert c3["attempt"] == 3 and c3["claim_id"] != c2["claim_id"]
    r = await client.post("/v1/experiments/e-fail/runner-result", json=_result(c2), headers=H(RUNNER_TOK))
    assert r.status_code == 409                                          # expired claim cannot post
    r = await client.post("/v1/experiments/e-fail/runner-failure", json={"claim_id": c3["claim_id"],
                                                                        "error": "oom"}, headers=H(RUNNER_TOK))
    assert r.json()["status"] == "FAILED"
    assert await _claim(client) is None


async def test_catalog_change_invalidates_only_on_param_spec_change(client):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-word", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    await client.post("/v1/experiments", json=_exp("e-mode", {"overrides": {"entry_mode": "market_on_break"}}),
                      headers=H(RESEARCH_TOK))
    # new version: wording + fidelity changed, rvol_min untouched, entry_mode choices changed
    params = [{**CATALOG["params"][0], "description": "reworded"}, CATALOG["params"][1],
              {**CATALOG["params"][2], "choices": ["production_confirm_limit", "stop_on_break"]}]
    await _publish_catalog(client, {**CATALOG, "catalog_version": "sha256-cat-0002", "params": params,
                                    "fidelity": PARTIAL})
    word = (await client.get("/v1/experiments/e-word", headers=H(READ_TOK))).json()["spec"]
    assert word["status"] == "QUEUED" and word["catalog_version"] == "sha256-cat-0002"
    assert word["variant"]["catalog_version"] == "sha256-cat-0002"
    assert word["evaluation_plan"]["catalog_version"] == "sha256-cat-0002"
    mode = (await client.get("/v1/experiments/e-mode", headers=H(READ_TOK))).json()["spec"]
    assert mode["status"] == "NOT_RUNNABLE" and "type/bounds/choices changed" in mode["status_reasons"][0]
    claim = await _claim(client)
    assert claim["experiment"]["experiment_id"] == "e-word" and claim["catalog_version"] == "sha256-cat-0002"
    # removed parameter / current now equal to the override → NOT_RUNNABLE
    await client.post("/v1/experiments", json=_exp("e-dz", {"overrides": {"dead_zone": None}}),
                      headers=H(RESEARCH_TOK))
    await _publish_catalog(client, {**CATALOG, "catalog_version": "sha256-cat-0003",
                                    "params": [CATALOG["params"][0], CATALOG["params"][2]]})
    dz = (await client.get("/v1/experiments/e-dz", headers=H(READ_TOK))).json()["spec"]
    assert dz["status"] == "NOT_RUNNABLE" and "removed from the catalog" in dz["status_reasons"][0]
    await client.post("/v1/experiments", json=_exp("e-cur", {"overrides": {"rvol_min": 2.0}}),
                      headers=H(RESEARCH_TOK))
    await _publish_catalog(client, {**CATALOG, "catalog_version": "sha256-cat-0004",
                                    "params": [{**CATALOG["params"][0], "current": 2.0}, *CATALOG["params"][1:]]})
    cur = (await client.get("/v1/experiments/e-cur", headers=H(READ_TOK))).json()["spec"]
    assert cur["status"] == "NOT_RUNNABLE" and "equals the current value" in cur["status_reasons"][0]


async def test_partial_fidelity_verdict_is_provisional(client, db):  # noqa: F811
    await _publish_catalog(client, {**CATALOG, "fidelity": PARTIAL})
    cat = (await client.get("/v1/experiments/catalog", headers=H(READ_TOK))).json()
    assert cat["fidelity"]["status"] == "partial"
    await client.post("/v1/experiments", json=_exp("e-prov", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    stamped = claim["experiment"]["evaluation_plan"]["fidelity"]               # stamped at claim
    # legacy string gaps (v1.2) are accepted and normalised: each affects "all" (v1.6)
    assert stamped["status"] == "partial" and [g["description"] for g in stamped["gaps"]] == PARTIAL["gaps"]
    assert {g["affects"] for g in stamped["gaps"]} == {"all"}
    r = await client.post("/v1/experiments/e-prov/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    body = r.json()
    assert body["verdict"] == "IMPROVED" and body["provisional"] is True
    assert body["status"] == "EVALUATED"                                       # no replication queued
    assert await _claim(client) is None
    item = (await client.get("/v1/experiments", headers=H(READ_TOK))).json()["items"][0]
    assert item["provisional"] is True and item["provisional_gaps"] == PARTIAL["gaps"]
    got = (await client.get("/v1/experiments/e-prov", headers=H(READ_TOK))).json()
    res = got["results"][0]["result"]
    assert res["provisional"] is True and res["acceptance_met"] is False
    assert (await client.get("/v1/experiments/promotions", headers=H(READ_TOK))).json()["items"] == []
    r = await client.post("/v1/experiments/e-prov/promotion-pr", json={"pr_url": "https://github.com/o/r/pull/1"},
                          headers=H(PROMOTER_TOK))
    assert r.status_code == 409
    counts = await experiment_outcome_counts(db)
    assert counts["improved"] == 0 and counts["provisional_improved"] == 1 and counts["provisional"] == 1
    assert counts["promotable"] == 0
    # once the engine matches live, the same variant is a new experiment (not a duplicate)
    await _publish_catalog(client, {**CATALOG, "catalog_version": "sha256-cat-0009"})
    r = await client.post("/v1/experiments", json=_exp("e-prov-2", {"overrides": {"rvol_min": 1.5}}),
                          headers=H(RESEARCH_TOK))
    assert r.status_code == 201 and r.json()["status"] == "QUEUED"


async def test_undeclared_fidelity_fails_closed(client):  # noqa: F811
    await _publish_catalog(client, {k: v for k, v in CATALOG.items() if k != "fidelity"})
    await client.post("/v1/experiments", json=_exp("e-undecl", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    r = await client.post("/v1/experiments/e-undecl/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    assert r.json()["provisional"] is True and r.json()["status"] == "EVALUATED"


async def test_fidelity_regression_before_replication_blocks_promotion(client):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-reg", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    r = await client.post("/v1/experiments/e-reg/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    assert r.json()["status"] == "QUEUED"
    await _publish_catalog(client, {**CATALOG, "catalog_version": "sha256-cat-0005", "fidelity": PARTIAL})
    rep = await _claim(client)
    assert rep["phase"] == "replication" and rep["catalog_version"] == "sha256-cat-0005"
    r = await client.post("/v1/experiments/e-reg/runner-result", json=_result(rep), headers=H(RUNNER_TOK))
    assert r.json()["provisional"] is True and r.json()["status"] == "EVALUATED"


async def test_admin_override_reject_is_audited(client):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-rej", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    r = await client.post("/v1/experiments/e-rej/promotion", json={"decision": "REJECTED", "reference": "x"},
                          headers=H(RESEARCH_TOK))
    assert r.status_code == 403
    r = await client.post("/v1/experiments/e-rej/promotion", json={"decision": "PROMOTED", "reference": "x"},
                          headers=H(ADMIN_TOK))
    assert r.status_code == 422                                          # admin cannot promote
    r = await client.post("/v1/experiments/e-rej/promotion",
                          json={"decision": "REJECTED", "reference": "duplicate of a merged change"},
                          headers=H(ADMIN_TOK))
    assert r.json()["status"] == "REJECTED"
    assert await _claim(client) is None
    items = (await client.get("/v1/audit/admin", headers=H(ADMIN_TOK))).json()["items"]
    assert {(i["path"], i["actor"], i["outcome"]) for i in items} >= {
        ("/v1/experiments/e-rej/promotion", "operator", "ALLOWED"),
        ("/v1/experiments/e-rej/promotion", "researcher", "DENIED")}


async def test_account_results_follow_environment_list(client):  # noqa: F811
    await client.post("/v1/experiments", json=_exp("e-env"), headers=H(RESEARCH_TOK))
    r = await client.post("/v1/experiments/e-env/results", json={
        "result_id": "res-live", "source_type": "LIVE_ACTUAL", "baseline_metrics": {"x": 1},
        "variant_metrics": {"x": 2}}, headers=H(RESEARCH_TOK))
    assert r.status_code == 201
    got = (await client.get("/v1/experiments/e-env", headers=H(HERMES_TOK))).json()   # paper-only
    assert got["results"] == []
    got = (await client.get("/v1/experiments/e-env", headers=H(READ_TOK))).json()     # unrestricted
    assert [x["result_id"] for x in got["results"]] == ["res-live"]


async def test_migration_backfills_legacy_experiments(db):  # noqa: F811
    from alt_agi.storage.experiment_loop import LEGACY_REASON
    from alt_agi.storage.migrations.m0014_experiment_loop import apply as migration_experiment_loop
    await db.run_async(lambda: db._db.execute(
        "INSERT INTO experiments VALUES ('legacy-1', 'h', '{}', now(), now(), 'd')"))
    await db.run_async(lambda: migration_experiment_loop(db._db))
    await db.run_async(lambda: migration_experiment_loop(db._db))        # idempotent
    rows = await db.run_async(lambda: db._db.execute(
        "SELECT status, status_reasons FROM experiment_lifecycle WHERE experiment_id='legacy-1'").fetchall())
    assert len(rows) == 1 and rows[0][0] == "NOT_RUNNABLE" and LEGACY_REASON in rows[0][1]


async def _publish_debrief(client, intel_id="debrief-fixture-1"):  # noqa: F811
    from tests.integration.test_data_integrity import _intel
    r = await client.post("/v1/intelligence", json=_intel(intel_id, skill_name="session-debrief"),
                          headers=H(PIPE_TOK))
    assert r.status_code in (200, 201), r.text


# ── autonomous cycle on fakes (MCP research run ⇄ runner ⇄ promotions) ───────

async def _mcp_research_propose(sess, overrides):
    cat = (await sess.call_tool("get_experiment_catalog", {})).structured_content
    past = (await sess.call_tool("list_experiments", {"limit": 25})).structured_content
    ev = [cat["evidence_id"], past["evidence_id"]]
    res = await sess.call_tool("create_experiment", {
        "hypothesis": "A higher RVOL floor removes low-conviction breakouts",
        "observed_problem": "low-RVOL entries stop out more often", "proposed_change": "raise rvol_min",
        "evaluation_metrics": ["expectancy_r"], "acceptance_criteria": ["pre-registered plan"],
        "supporting_evidence": ev, **_challenge_tool(ev[0]),
        "variant": {"overrides": overrides}})
    return cat, past, res


async def test_autonomous_cycle_on_fakes(client, db):  # noqa: F811
    await _publish_catalog(client)
    # 1. scheduled research run proposes one runnable variant via MCP
    run1 = await _activate("agr_research00001", skill="strategy-optimization")
    async with mcp_session(HERMES_TOK) as sess:
        cat, past, res = await _mcp_research_propose(sess, {"rvol_min": 1.5})
        assert cat["catalog"]["catalog_version"] == "sha256-cat-0001" and past["items"] == []
        assert not res.is_error, res.content
        created = res.structured_content
        assert created["created"] and created["status"] == "QUEUED"
    exp_id = created["experiment_id"]
    assert f"experiment:{exp_id}" in await AgentRunRepo(db).produced_records(run1)
    assert await service._runnable_experiments("strategy-optimization", run1) == [f"experiment:{exp_id}"]
    service.state().active = None
    # 2. runner: primary IMPROVED → replication auto-queued → IMPROVED → PROMOTABLE
    claim = await _claim(client)
    assert claim["experiment"]["experiment_id"] == exp_id
    r = await client.post(f"/v1/experiments/{exp_id}/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    assert r.json()["status"] == "QUEUED"
    rep = await _claim(client)
    r = await client.post(f"/v1/experiments/{exp_id}/runner-result", json=_result(rep), headers=H(RUNNER_TOK))
    assert r.json()["status"] == "PROMOTABLE"
    # 3. appears in /promotions
    promos = (await client.get("/v1/experiments/promotions", headers=H(READ_TOK))).json()["items"]
    assert [p["experiment_id"] for p in promos] == [exp_id]
    # 4. next research run sees it and does not re-propose: the identical variant is
    #    deduplicated; the duplicate justifies the no-op only after the run also read the
    #    catalog, the experiments list AND a recent session debrief
    await _publish_debrief(client)
    run2 = await _activate("agr_research00002", skill="strategy-optimization")
    async with mcp_session(HERMES_TOK) as sess:
        _cat, past, res = await _mcp_research_propose(sess, {"rvol_min": 1.5})
        seen = {i["experiment_id"]: i for i in past["items"]}
        assert seen[exp_id]["status"] == "PROMOTABLE" and seen[exp_id]["replication_verdict"] == "IMPROVED"
        dup = res.structured_content
        assert not res.is_error and dup["duplicate"] and dup["experiment_id"] == exp_id
        no_op = await sess.call_tool("report_no_op", {"reason": "already PROMOTABLE",
                                                      "evidence_ids": [dup["evidence_id"]]})
        assert no_op.is_error and "recent" in no_op.content[0].text      # no debrief read yet
        deb = await sess.call_tool("list_intelligence", {"skill_name": "session-debrief"})
        assert not deb.is_error and deb.structured_content["items"], deb.content
        no_op = await sess.call_tool("report_no_op", {"reason": "already PROMOTABLE",
                                                      "evidence_ids": [dup["evidence_id"]]})
        assert not no_op.is_error, no_op.content
    assert await AgentRunRepo(db).produced_records(run2) == []
    row2 = await AgentRunRepo(db).get(run2)
    assert row2["outcome"] == "no_op" and row2["outcome_detail"]["justification"] == "duplicate"
    counts = await experiment_outcome_counts(db)
    assert counts["proposed"] == 1 and counts["promotable"] == 1
    assert counts["no_ops"] == 1 and counts["duplicate_no_ops"] == 1          # low-quality, counted apart


async def test_queue_full_no_op_cannot_be_gamed(client, db, monkeypatch):  # noqa: F811
    await _publish_catalog(client)
    run_id = await _activate("agr_research00003", skill="strategy-optimization")
    async with mcp_session(HERMES_TOK) as sess:
        cat = (await sess.call_tool("get_experiment_catalog", {})).structured_content
        assert cat["queue"]["full"] is False
        # an unrelated read (queue not full) does not justify a no-op
        res = await sess.call_tool("report_no_op", {"reason": "queue full", "evidence_ids": [cat["evidence_id"]]})
        assert res.is_error and "not justified" in res.content[0].text
        # a foreign / fabricated id does not either
        res = await sess.call_tool("report_no_op", {"reason": "x", "evidence_ids": ["ev_fabricated"]})
        assert res.is_error
        # a duplicate outcome without having read list_experiments does not either
        await client.post("/v1/experiments", json=_exp("e-pre", {"overrides": {"rvol_min": 1.5}}),
                          headers=H(RESEARCH_TOK))
        ev = cat["evidence_id"]
        dup = (await sess.call_tool("create_experiment", {
            "hypothesis": "h", "observed_problem": "p", "proposed_change": "c", "evaluation_metrics": ["m"],
            "acceptance_criteria": ["a"], "supporting_evidence": [ev], **_challenge_tool(ev),
            "variant": {"overrides": {"rvol_min": 1.5}}})).structured_content
        assert dup["duplicate"]
        res = await sess.call_tool("report_no_op", {"reason": "dup", "evidence_ids": [dup["evidence_id"]]})
        assert res.is_error
        # the real queue-full refusal does
        monkeypatch.setattr(settings, "EXPERIMENT_MAX_QUEUED", 1)
        res = await sess.call_tool("create_experiment", {
            "hypothesis": "h", "observed_problem": "p", "proposed_change": "c", "evaluation_metrics": ["m"],
            "acceptance_criteria": ["a"], "supporting_evidence": [ev], **_challenge_tool(ev),
            "variant": {"overrides": {"rvol_min": 2.5}}})
        assert res.is_error and "queue full" in res.content[0].text
        ev_full = res.content[0].text.split("evidence_id ")[1].rstrip(".")
        res = await sess.call_tool("report_no_op", {"reason": "queue full", "evidence_ids": [ev_full]})
        assert not res.is_error, res.content
    assert (await AgentRunRepo(db).get(run_id))["outcome"] == "no_op"


async def test_research_run_verification_counts_runnable_experiment(db, monkeypatch, client):  # noqa: F811
    from alt_agi.adapters.agent_harness import RunResult
    await _publish_catalog(client)
    run_id = await _activate("agr_research00004", skill="strategy-optimization")
    async with mcp_session(HERMES_TOK) as sess:
        _c, _p, res = await _mcp_research_propose(sess, {"entry_mode": "market_on_break"})
        assert not res.is_error

    async def _gw_completed(*a, **k):
        return {"status": "completed"}
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)
    fields = await service._verify(run_id, RunResult(run_id="run_x", status="completed", skill_loaded=True))
    assert fields["verified"], fields["error"]
    assert fields["outcome"] == "published"


# ── v1.3 review fixes ────────────────────────────────────────────────────────

async def test_time_range_bounds_checked_at_create_not_by_runner(client):  # noqa: F811
    await _publish_catalog(client)
    for exp_id, dz, frag in (("e-dz-wide", ["09:00", "15:59"], "starts before min"),
                             ("e-dz-late", ["15:00", "16:00"], "ends after max"),
                             ("e-dz-long", ["10:00", "12:00"], "max_minutes 90")):
        r = await client.post("/v1/experiments", json=_exp(exp_id, {"overrides": {"dead_zone": dz}}),
                              headers=H(RESEARCH_TOK))
        assert r.status_code == 201 and r.json()["status"] == "NOT_RUNNABLE", r.text
        assert any(frag in x for x in r.json()["status_reasons"]), r.json()
    assert await _claim(client) is None                                    # nothing burns runner attempts
    r = await client.post("/v1/experiments", json=_exp("e-dz-ok", {"overrides": {"dead_zone": ["10:00", "11:00"]}}),
                          headers=H(RESEARCH_TOK))
    assert r.json()["status"] == "QUEUED"
    bad = {**CATALOG, "catalog_version": "sha256-nobounds",
           "params": [CATALOG["params"][0], {"name": "dead_zone", "type": "time_range|null",
                                             "current": ["10:00", "10:30"]}]}
    r = await client.put("/v1/experiments/catalog", json=bad, headers=H(RUNNER_TOK))
    assert r.status_code == 422 and "max_minutes" in r.text


async def test_runner_result_daily_series_validated(client):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-day", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    td = claim["trading_dates"]
    assert len(td["in_sample"]) == claim["window"]["in_sample_days"]
    assert len(td["out_of_sample"]) == claim["window"]["out_of_sample_days"]
    body = _result(claim)
    no_daily = json.loads(json.dumps(body))
    del no_daily["arms"]["baseline"]["full"]["daily"]
    r = await client.post("/v1/experiments/e-day/runner-result", json=no_daily, headers=H(RUNNER_TOK))
    assert r.status_code == 422
    # both arms skip the last OOS day (consistent with each other, not with the plan window)
    short = _result({**claim, "trading_dates": {"in_sample": td["in_sample"],
                                                "out_of_sample": td["out_of_sample"][:-1]}})
    r = await client.post("/v1/experiments/e-day/runner-result", json=short, headers=H(RUNNER_TOK))
    assert r.status_code == 422 and "must list every trading day" in r.text and td["out_of_sample"][-1] in r.text
    # arms on different day lists
    mixed = json.loads(json.dumps(body))
    mixed["arms"]["variant"] = short["arms"]["variant"]
    r = await client.post("/v1/experiments/e-day/runner-result", json=mixed, headers=H(RUNNER_TOK))
    assert r.status_code == 422 and "daily date lists differ" in r.text
    # missing baseline_digest
    r = await client.post("/v1/experiments/e-day/runner-result",
                          json={k: v for k, v in body.items() if k != "baseline_digest"}, headers=H(RUNNER_TOK))
    assert r.status_code == 422
    r = await client.post("/v1/experiments/e-day/runner-result", json=body, headers=H(RUNNER_TOK))
    out = r.json()
    assert r.status_code == 201 and out["verdict"] == "IMPROVED" and out["provisional"] is False
    ev = out["evaluation"]
    assert ev["paired"]["days"] == claim["window"]["trading_days"] and ev["paired"]["p_value"] < 0.05
    assert "welch" in ev
    res = (await client.get("/v1/experiments/e-day", headers=H(READ_TOK))).json()["results"][0]["result"]
    assert "daily" not in res["arms"]["baseline"]["full"] and len(res["daily_digest"]) == 64
    plan = (await client.get("/v1/experiments/e-day", headers=H(READ_TOK))).json()["spec"]["evaluation_plan"]
    assert plan["primary_engine_ref"] == ENGINE and plan["baseline_digest"] == BASELINE_DIGEST
    assert plan["primary_engine_digest"] == ENGINE_DIGEST
    assert plan["plan_version"] == 2 and "paired" in plan["test"]


@pytest.mark.parametrize("ref", [ENGINE + "-dirty", "unknown", ENGINE[:12], ENGINE.upper()])
async def test_unclean_engine_ref_is_provisional(client, ref):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-dirty", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    r = await client.post("/v1/experiments/e-dirty/runner-result", json=_result(claim, engine_ref=ref),
                          headers=H(RUNNER_TOK))
    out = r.json()
    assert out["verdict"] == "IMPROVED" and out["provisional"] is True and out["status"] == "EVALUATED"
    assert "engine_ref not clean" in out["provisional_reasons"]
    assert await _claim(client) is None                                    # no replication queued


@pytest.mark.parametrize("digest", [None, "", "E" * 64, "e" * 63, ENGINE])
async def test_missing_or_invalid_engine_digest_is_provisional(client, digest):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-nodig", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    body = _result(claim, engine_digest=digest)
    if digest is None:
        body.pop("engine_digest")
    r = await client.post("/v1/experiments/e-nodig/runner-result", json=body, headers=H(RUNNER_TOK))
    out = r.json()
    assert r.status_code == 201 and out["verdict"] == "IMPROVED" and out["provisional"] is True
    assert out["status"] == "EVALUATED" and "engine_digest missing" in out["provisional_reasons"]
    assert await _claim(client) is None                                    # no replication queued
    spec = (await client.get("/v1/experiments/e-nodig", headers=H(READ_TOK))).json()["spec"]
    assert spec["evaluation_plan"]["primary_engine_digest"] is None


async def test_replication_with_new_engine_ref_same_digest_is_promotable(client):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-ref", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    await client.post("/v1/experiments/e-ref/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    rep = await _claim(client)
    r = await client.post("/v1/experiments/e-ref/runner-result",
                          json=_result(rep, engine_ref="fedcba9876543210fedcba9876543210fedcba98"),
                          headers=H(RUNNER_TOK))
    out = r.json()
    assert out["verdict"] == "IMPROVED" and out["status"] == "PROMOTABLE" and out["provisional"] is False


@pytest.mark.parametrize("field, value, reason", [
    ("engine_digest", "f" * 64, "engine changed"),
    ("baseline_digest", "c" * 64, "baseline changed"),
])
async def test_replication_must_match_primary_engine_and_baseline(client, field, value, reason):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-pin", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    await client.post("/v1/experiments/e-pin/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    rep = await _claim(client)
    assert rep["pinned"] == {"engine_digest": ENGINE_DIGEST, "baseline_digest": BASELINE_DIGEST,
                             "engine_ref": ENGINE}
    r = await client.post("/v1/experiments/e-pin/runner-result", json=_result(rep, **{field: value}),
                          headers=H(RUNNER_TOK))
    out = r.json()
    assert out["verdict"] == "IMPROVED" and out["status"] == "NOT_REPLICATED" and out["provisional"] is True
    spec = (await client.get("/v1/experiments/e-pin", headers=H(READ_TOK))).json()["spec"]
    assert reason in spec["status_reasons"][0]
    assert (await client.get("/v1/experiments/promotions", headers=H(READ_TOK))).json()["items"] == []


async def test_baseline_change_blocks_queued_replication_only(client):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-rep", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    await client.post("/v1/experiments/e-rep/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    await client.post("/v1/experiments", json=_exp("e-pri", {"overrides": {"rvol_min": 2.5}}),
                      headers=H(RESEARCH_TOK))
    # new catalog: a NON-overridden parameter's current (the baseline) changes
    params = [CATALOG["params"][0], CATALOG["params"][1],
              {**CATALOG["params"][2], "current": "market_on_break"}]
    await _publish_catalog(client, {**CATALOG, "catalog_version": "sha256-cat-base2", "params": params})
    rep = (await client.get("/v1/experiments/e-rep", headers=H(READ_TOK))).json()["spec"]
    assert rep["status"] == "NOT_RUNNABLE" and "baseline changed (entry_mode)" in rep["status_reasons"][0]
    pri = (await client.get("/v1/experiments/e-pri", headers=H(READ_TOK))).json()["spec"]
    assert pri["status"] == "QUEUED" and pri["catalog_version"] == "sha256-cat-base2"   # primary: new baseline ok


async def test_duplicate_no_op_cap(client, db, monkeypatch):  # noqa: F811
    await _publish_catalog(client)
    await _publish_debrief(client)
    await client.post("/v1/experiments", json=_exp("e-known", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    monkeypatch.setattr(settings, "EXPERIMENT_MAX_DUPLICATE_NO_OPS", 0)
    await _activate("agr_research00009", skill="strategy-optimization")
    async with mcp_session(HERMES_TOK) as sess:
        await sess.call_tool("list_intelligence", {"skill_name": "session-debrief"})
        _cat, _past, res = await _mcp_research_propose(sess, {"rvol_min": 1.5})
        dup = res.structured_content
        assert dup["duplicate"]
        res = await sess.call_tool("report_no_op", {"reason": "dup", "evidence_ids": [dup["evidence_id"]]})
        assert res.is_error and "cap reached" in res.content[0].text


async def test_migration_14_upgrades_a_version_13_file(monkeypatch):
    """Migration 13 (agent_finding_issues, PR #7) then 14 (experiment loop). A real version-13
    file — built by the actual MIGRATIONS up to 13 — upgrades to 14 keeping its issue rows and
    backfilling legacy experiments NOT_RUNNABLE; 14 is self-contained, so a version-12 file
    also reaches 14 (13 applied on the way). Both entries are idempotent."""
    import duckdb

    from alt_agi.storage import duckdb_database as dd
    versions = [m[0] for m in dd.MIGRATIONS]
    assert dd.LATEST_SCHEMA_VERSION >= 16 and versions[versions.index(13):versions.index(16) + 1] == [13, 14, 15, 16]

    def _tables(conn):
        return {r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables").fetchall()}

    for start in (12, 13):
        conn = duckdb.connect(":memory:")
        with monkeypatch.context() as m:                    # build the file as of `start`
            m.setattr(dd, "MIGRATIONS", [x for x in dd.MIGRATIONS if x[0] <= start])
            m.setattr(dd, "LATEST_SCHEMA_VERSION", start)
            assert dd.apply_schema(conn) == start
        assert ("agent_finding_issues" in _tables(conn)) == (start == 13)
        if start == 13:
            conn.execute("INSERT INTO agent_finding_issues (finding_id, issue_url, issue_number, filed_by, "
                         "filed_at) VALUES ('f1', 'https://github.com/o/r/issues/1', 1, 'p', now())")
        conn.execute("INSERT INTO experiments VALUES ('legacy-x', 'h', '{}', now(), now(), 'd')")
        assert "experiment_lifecycle" not in _tables(conn)
        assert dd.apply_schema(conn) == dd.LATEST_SCHEMA_VERSION
        tables = _tables(conn)
        assert {"agent_finding_issues", "experiment_catalogs", "experiment_lifecycle"} <= tables
        if start == 13:
            assert conn.execute("SELECT count(*) FROM agent_finding_issues").fetchone()[0] == 1
        assert conn.execute("SELECT status FROM experiment_lifecycle WHERE experiment_id='legacy-x'"
                            ).fetchone()[0] == "NOT_RUNNABLE"
        for _, _, fn in dd.MIGRATIONS[-4:]:                 # all entries idempotent
            fn(conn)
        assert dd.apply_schema(conn) == dd.LATEST_SCHEMA_VERSION                  # idempotent re-open
        conn.close()


# ── second review round ──────────────────────────────────────────────────────

async def test_client_result_ids_cannot_squat_runner_slots(client):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-a", {"overrides": {"rvol_min": 1.5}}), headers=H(RESEARCH_TOK))
    await client.post("/v1/experiments", json=_exp("e-b"), headers=H(RESEARCH_TOK))
    for rid in ("e-a-replication", "e-a-primary", "anything-primary"):
        r = await client.post("/v1/experiments/e-b/results", json={"result_id": rid, "source_type": "HISTORICAL_REPLAY"},
                              headers=H(RESEARCH_TOK))
        assert r.status_code == 422 and "reserved" in r.text


async def test_failed_variant_can_be_retested(client, db):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-out", {"overrides": {"rvol_min": 1.5}}), headers=H(RESEARCH_TOK))
    await db.run_async(lambda: db._db.execute(
        "UPDATE experiment_lifecycle SET status='FAILED' WHERE experiment_id='e-out'"))
    r = await client.post("/v1/experiments", json=_exp("e-out-2", {"overrides": {"rvol_min": 1.5}}),
                          headers=H(RESEARCH_TOK))
    assert r.status_code == 201 and r.json()["status"] == "QUEUED" and not r.json().get("duplicate")


async def test_pr_url_unique_across_experiments(client, db):  # noqa: F811
    await _publish_catalog(client)
    for eid, v in (("e-p1", 1.5), ("e-p2", 2.5)):
        await client.post("/v1/experiments", json=_exp(eid, {"overrides": {"rvol_min": v}}), headers=H(RESEARCH_TOK))
    await db.run_async(lambda: db._db.execute(
        "UPDATE experiment_lifecycle SET status='PROMOTABLE' WHERE experiment_id IN ('e-p1','e-p2')"))
    pr = "https://github.com/o/r/pull/7"
    assert (await client.post("/v1/experiments/e-p1/promotion-pr", json={"pr_url": pr},
                              headers=H(PROMOTER_TOK))).status_code == 201
    r = await client.post("/v1/experiments/e-p2/promotion-pr", json={"pr_url": pr}, headers=H(PROMOTER_TOK))
    assert r.status_code == 409 and "e-p1" in r.text


async def test_expired_claim_result_rejected_and_swept(client, db):  # noqa: F811
    from alt_agi.storage.experiment_loop import ExperimentLoopRepo
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-exp", {"overrides": {"rvol_min": 1.5}}), headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    past = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db.run_async(lambda: db._db.execute(
        "UPDATE experiment_lifecycle SET claim_expires_at=? WHERE experiment_id='e-exp'", [past]))
    r = await client.post("/v1/experiments/e-exp/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    assert r.status_code == 409 and "expired" in r.text
    await ExperimentLoopRepo(db).expire_claims(settings.EXPERIMENT_MAX_ATTEMPTS)     # periodic sweep
    spec = (await client.get("/v1/experiments/e-exp", headers=H(READ_TOK))).json()["spec"]
    assert spec["status"] == "QUEUED" and spec["attempts"] == 1


async def test_value_verdict_counts_only_non_provisional_improved_experiments(client, db, monkeypatch):  # noqa: F811
    """PR #7's value verdict reads experiment_outcome_counts: a non-provisional IMPROVED
    (→ PROMOTABLE) experiment is a value point; a provisional IMPROVED one is not."""
    from alt_agi.agent_tier.value import experiment_outcomes, value_verdict
    await _publish_catalog(client, {**CATALOG, "fidelity": PARTIAL})
    await client.post("/v1/experiments", json=_exp("e-val-prov", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    r = await client.post("/v1/experiments/e-val-prov/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    assert r.json()["verdict"] == "IMPROVED" and r.json()["provisional"] is True
    out = await experiment_outcomes(db)
    assert out["experiments_evaluated"] == 1 and out["experiments_improved"] == 0
    assert out["counts"]["provisional_improved"] == 1

    await _publish_catalog(client, {**CATALOG, "catalog_version": "sha256-cat-0042"})
    await client.post("/v1/experiments", json=_exp("e-val-full", {"overrides": {"rvol_min": 2.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    assert claim["experiment"]["experiment_id"] == "e-val-full"
    r = await client.post("/v1/experiments/e-val-full/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    assert r.json()["verdict"] == "IMPROVED" and not r.json()["provisional"]
    rep = await _claim(client)
    r = await client.post("/v1/experiments/e-val-full/runner-result", json=_result(rep), headers=H(RUNNER_TOK))
    assert r.json()["status"] == "PROMOTABLE"

    out = await experiment_outcomes(db)
    assert out["experiments_evaluated"] == 2 and out["experiments_improved"] == 1
    assert out["counts"]["promotable"] == 1 and out["counts"]["provisional_improved"] == 1
    monkeypatch.setattr(settings, "AGENT_VALUE_START_DATE", "2026-12-01")
    v = await value_verdict(datetime(2026, 12, 16, 17, 0, tzinfo=timezone.utc))
    exps = v["overall"]["experiments"]
    # experiments proposed by a non-agent principal are not agent value
    assert exps["experiments_improved"] == 0 and exps["proposed"] == 0 and v["overall"]["value_points"] == 0
    # the same experiments attributed to an agent run (agr_…) count
    await db.run_async(lambda: db._db.execute(
        "UPDATE experiment_lifecycle SET producer_run_id='agr_valueexp0001'").fetchall())
    v = await value_verdict(datetime(2026, 12, 16, 17, 0, tzinfo=timezone.utc))
    exps = v["overall"]["experiments"]
    assert exps["experiments_improved"] == 1 and v["overall"]["value_points"] == 1
    assert exps["proposed"] == 2 and exps["by_status"].get("PROMOTABLE") == 1   # lifecycle status, not spec
    assert exps["counts"]["proposed"] == 2
    from alt_agi.agent_tier.value import agent_value
    rep = (await agent_value())["experiments"]
    assert rep["proposed"] == 2 and rep["by_status"].get("PROMOTABLE") == 1 and "QUEUED" not in rep["by_status"]
    assert v["verdict"] == "COLLECTING"          # 12 of AGENT_VALUE_MIN_DAYS trading days
    monkeypatch.setattr(settings, "AGENT_VALUE_MIN_DAYS", 5)
    v = await value_verdict(datetime(2026, 12, 16, 17, 0, tzinfo=timezone.utc))
    assert "1 improved experiment(s)" in v["reason"] and v["overall"]["value_points"] == 1
    # experiments recorded before the window start are outside the report
    monkeypatch.setattr(settings, "AGENT_VALUE_START_DATE", "2099-01-02")
    v = await value_verdict(datetime(2099, 1, 5, 17, 0, tzinfo=timezone.utc))
    assert v["overall"]["experiments"]["experiments_improved"] == 0
    assert v["overall"]["experiments"]["counts"]["proposed"] == 0


# ── v1.5 intra-bar ambiguity robustness ──────────────────────────────────────

def _arms_for(claim: dict, *, base=0.05, var=0.10, n=5000, n_oos=1500) -> dict:
    dates = claim["trading_dates"]
    return _base_result(claim, dates["in_sample"], dates["out_of_sample"], base, var, n, n_oos)["arms"]


async def _queued_claim(client, exp_id: str) -> dict:
    await _publish_catalog(client)
    r = await client.post("/v1/experiments", json=_exp(exp_id, {"overrides": {"rvol_min": 1.5}}),
                          headers=H(RESEARCH_TOK))
    assert r.status_code in (200, 201), r.text
    return await _claim(client)


async def test_ambiguity_both_modes_improved_replicates(client, db):  # noqa: F811
    from alt_agi.mcp_server.server import summarize_experiment
    claim = await _queued_claim(client, "e-rob")
    r = await client.post("/v1/experiments/e-rob/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    body = r.json()
    both = {"conservative": "IMPROVED", "optimistic": "IMPROVED"}
    assert body["verdict"] == "IMPROVED" and body["status"] == "QUEUED" and body["provisional"] is False
    assert body["mode_verdicts"] == both and body["evaluation"]["mode_verdicts"] == both
    item = (await client.get("/v1/experiments", headers=H(READ_TOK))).json()["items"][0]
    assert item["mode_verdicts"] == both and item["replication_mode_verdicts"] is None
    assert summarize_experiment(item)["mode_verdicts"] == both
    res = (await client.get("/v1/experiments/e-rob", headers=H(READ_TOK))).json()["results"][0]["result"]
    assert set(res["mode_evaluations"]) == {"conservative", "optimistic"}
    assert set(res["mode_daily_digests"]) == {"conservative", "optimistic"}
    assert "daily" not in res["mode_arms"]["optimistic"]["variant"]["full"]
    ExperimentResult.model_validate({**res, "recorded_at": "2026-12-17T00:00:00Z"})
    rep = await _claim(client)
    assert rep["phase"] == "replication"
    r = await client.post("/v1/experiments/e-rob/runner-result", json=_result(rep, phase="replication"),
                          headers=H(RUNNER_TOK))
    assert r.json()["status"] == "PROMOTABLE"
    item = (await client.get("/v1/experiments", headers=H(READ_TOK))).json()["items"][0]
    assert item["replication_mode_verdicts"] == both
    counts = await experiment_outcome_counts(db)
    assert counts["improved"] == 1 and counts["promotable"] == 1 and counts["ambiguity_sensitive"] == 0


async def test_ambiguity_modes_disagree_is_inconclusive(client, db):  # noqa: F811
    claim = await _queued_claim(client, "e-sens")
    r = await client.post("/v1/experiments/e-sens/runner-result",
                          json=_result(claim, optimistic=_arms_for(claim, var=0.05)), headers=H(RUNNER_TOK))
    body = r.json()
    assert r.status_code == 201, body
    assert body["mode_verdicts"] == {"conservative": "IMPROVED", "optimistic": "NO_EFFECT"}
    assert body["verdict"] == "INCONCLUSIVE" and body["status"] == "EVALUATED"
    assert body["evaluation"]["reasons"][0].startswith("ambiguity-sensitive")
    assert await _claim(client) is None                                        # no replication
    counts = await experiment_outcome_counts(db)
    assert counts["improved"] == 0 and counts["inconclusive"] == 1 and counts["ambiguity_sensitive"] == 1


async def test_ambiguity_sensitive_replication_is_not_replicated(client):  # noqa: F811
    claim = await _queued_claim(client, "e-rep-sens")
    await client.post("/v1/experiments/e-rep-sens/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    rep = await _claim(client)
    r = await client.post("/v1/experiments/e-rep-sens/runner-result",
                          json=_result(rep, phase="replication", optimistic=_arms_for(rep, var=0.05)),
                          headers=H(RUNNER_TOK))
    assert r.json()["verdict"] == "INCONCLUSIVE" and r.json()["status"] == "NOT_REPLICATED"


async def test_missing_modes_is_provisional(client, db):  # noqa: F811
    claim = await _queued_claim(client, "e-nomodes")
    r = await client.post("/v1/experiments/e-nomodes/runner-result", json=_result(claim, modes=None),
                          headers=H(RUNNER_TOK))
    body = r.json()
    assert body["verdict"] == "IMPROVED" and body["provisional"] is True and body["status"] == "EVALUATED"
    assert body["provisional_reasons"] == ["ambiguity robustness unavailable"]
    assert body["mode_verdicts"] is None
    assert await _claim(client) is None
    item = (await client.get("/v1/experiments", headers=H(READ_TOK))).json()["items"][0]
    assert item["provisional"] is True and item["mode_verdicts"] is None
    counts = await experiment_outcome_counts(db)
    assert counts["improved"] == 0 and counts["provisional_improved"] == 1


async def test_invalid_modes_payload_422(client):  # noqa: F811
    claim = await _queued_claim(client, "e-badmodes")
    arms = _arms_for(claim)
    dates = claim["trading_dates"]
    bad_sum = json.loads(json.dumps(arms))
    bad_sum["variant"]["full"]["daily"][0]["sum_r"] += 1.0
    short = {a: arm(dates["in_sample"][1:], dates["out_of_sample"], 5000, 1500, is_exp=e, oos_exp=e, pattern=p)
             for a, e, p in (("baseline", 0.05, 0), ("variant", 0.10, 1))}
    cases = [
        {"conservative": arms},                                     # optimistic missing
        {"conservative": arms, "bad name!": arms},                  # corner name not allowed
        {"conservative": arms, "optimistic": {"baseline": arms["baseline"]}},  # one arm
        {"conservative": arms, "optimistic": bad_sum},              # daily sums do not add up
        {"conservative": arms, "optimistic": short},                # daily coverage ≠ plan window
        {"conservative": _arms_for(claim, var=0.2), "optimistic": arms},  # arms ≠ conservative
    ]
    for modes in cases:
        r = await client.post("/v1/experiments/e-badmodes/runner-result", json=_result(claim, modes=modes),
                              headers=H(RUNNER_TOK))
        assert r.status_code == 422, (modes.keys(), r.text)
    # the claim is still open: a valid result is accepted afterwards
    r = await client.post("/v1/experiments/e-badmodes/runner-result", json=_result(claim), headers=H(RUNNER_TOK))
    assert r.status_code == 201


# ── v1.6 bracketed fidelity corners + per-parameter fidelity gating ──────────

CORNERS = ("amb=conservative|fill=through|exit=stop_first", "amb=optimistic|fill=touch|exit=target_first",
           "amb=conservative|fill=through|exit=target_first")
PER_PARAM = {"status": "partial", "gaps": [
    {"id": "entry-confirm-limit", "description": "live confirm-limit entry not modelled",
     "affects": ["entry_mode"]},
    {"id": "rs-filter", "description": "rs_filter applied live only", "affects": ["rs_filter"]}]}


def _per_param_catalog(version: str = "sha256-cat-pp01", fidelity=PER_PARAM, **param_flags) -> dict:
    params = [{**p, **({"fidelity_ok": param_flags[p["name"]]} if p["name"] in param_flags else {})}
              for p in CATALOG["params"]]
    return {**CATALOG, "catalog_version": version, "params": params, "fidelity": fidelity}


def _corner_result(claim: dict, corners: dict | None = None, **kw) -> dict:
    body = _result(claim, modes=None, **kw)
    body["modes"] = corners or {c: body["arms"] for c in CORNERS}
    return body


async def test_per_param_fidelity_gates_only_affected_overrides(client, db):  # noqa: F811
    await _publish_catalog(client, _per_param_catalog(rvol_min=True, entry_mode=False))
    cat = (await client.get("/v1/experiments/catalog", headers=H(READ_TOK))).json()
    assert cat["param_fidelity"] == {"rvol_min": True, "dead_zone": True, "entry_mode": False}
    # rvol_min is not affected by any gap → eligible for replication despite status=partial
    await client.post("/v1/experiments", json=_exp("e-pp-ok", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    assert claim["experiment"]["evaluation_plan"]["param_fidelity"] == {"rvol_min": True}
    r = await client.post("/v1/experiments/e-pp-ok/runner-result", json=_corner_result(claim), headers=H(RUNNER_TOK))
    assert r.json()["provisional"] is False and r.json()["status"] == "QUEUED", r.text
    rep = await _claim(client)
    r = await client.post("/v1/experiments/e-pp-ok/runner-result", json=_corner_result(rep), headers=H(RUNNER_TOK))
    assert r.json()["status"] == "PROMOTABLE"
    # entry_mode has fidelity_ok=false → provisional, reason names the parameter and the gap
    await client.post("/v1/experiments", json=_exp("e-pp-bad", {"overrides": {"entry_mode": "market_on_break"}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    r = await client.post("/v1/experiments/e-pp-bad/runner-result", json=_corner_result(claim),
                          headers=H(RUNNER_TOK))
    body = r.json()
    assert body["provisional"] is True and body["status"] == "EVALUATED"
    assert body["provisional_reasons"] == ["entry_mode: fidelity_ok=false (live confirm-limit entry not modelled)"]
    # a mixed variant is provisional too (any overridden param not fidelity_ok)
    await client.post("/v1/experiments", json=_exp("e-pp-mix", {"overrides": {"rvol_min": 2.5,
                                                                              "entry_mode": "market_on_break"}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    r = await client.post("/v1/experiments/e-pp-mix/runner-result", json=_corner_result(claim),
                          headers=H(RUNNER_TOK))
    assert r.json()["provisional"] is True
    counts = await experiment_outcome_counts(db)
    assert counts["promotable"] == 1 and counts["provisional"] == 2


async def test_gap_affecting_all_and_derived_flags(client):  # noqa: F811
    # fidelity_ok absent → derived: a gap naming the parameter blocks it
    await _publish_catalog(client, _per_param_catalog(
        "sha256-cat-pp02", {"status": "partial", "gaps": [
            {"id": "g1", "description": "rvol computed on SIP", "affects": ["rvol_min"]}]}))
    await client.post("/v1/experiments", json=_exp("e-der", {"overrides": {"rvol_min": 1.5}}), headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    r = await client.post("/v1/experiments/e-der/runner-result", json=_corner_result(claim), headers=H(RUNNER_TOK))
    assert r.json()["provisional_reasons"] == ["rvol_min: fidelity_ok=false (rvol computed on SIP)"]
    # a gap with affects="all" makes every experiment provisional
    await _publish_catalog(client, _per_param_catalog(
        "sha256-cat-pp03", {"status": "partial", "gaps": [
            {"id": "g-all", "description": "fills modelled from bars", "affects": "all"}]}))
    await client.post("/v1/experiments", json=_exp("e-all", {"overrides": {"dead_zone": None}}),
                      headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    r = await client.post("/v1/experiments/e-all/runner-result", json=_corner_result(claim), headers=H(RUNNER_TOK))
    assert r.json()["provisional"] is True and r.json()["provisional_reasons"] == ["fills modelled from bars"]


@pytest.mark.parametrize("fidelity, flags", [
    (PER_PARAM, {"entry_mode": True}),                                       # flag contradicts a gap
    ({"status": "partial", "gaps": [{"id": "a", "description": "x", "affects": "all"}]}, {"rvol_min": True}),
    ({"status": "matched", "gaps": [{"id": "a", "description": "x", "affects": "all"}]}, {}),
    ({"status": "partial", "gaps": [{"id": "a", "description": "x", "affects": ["rvol_min"]},
                                    {"id": "a", "description": "y", "affects": ["dead_zone"]}]}, {}),
])
async def test_inconsistent_fidelity_catalog_422(client, fidelity, flags):  # noqa: F811
    r = await client.put("/v1/experiments/catalog", json=_per_param_catalog("sha256-cat-bad1", fidelity, **flags),
                         headers=H(RUNNER_TOK))
    assert r.status_code == 422, r.text


def test_legacy_fidelity_shape_and_dedupe_identity_unchanged():
    from alt_agi.analytics.experiment_eval import fidelity_token
    from alt_agi.contracts.experiments import (
        ExperimentCatalog,
        fidelity_provisional_reasons,
        normalize_fidelity,
    )
    legacy = normalize_fidelity(PARTIAL)
    assert [g["affects"] for g in legacy["gaps"]] == ["all", "all"]
    assert fidelity_provisional_reasons(PARTIAL, None, {"rvol_min": 2}) == PARTIAL["gaps"]
    # the dedupe token equals the v1.2 catalog-level status for legacy catalogs
    v = {"base_preset": "production", "overrides": {"rvol_min": 1.5}}
    assert fidelity_token(v, {**CATALOG, "fidelity": PARTIAL}) == "partial"
    assert fidelity_token(v, CATALOG) == "matched"
    assert fidelity_token(v, {k: x for k, x in CATALOG.items() if k != "fidelity"}) == "partial"
    assert fidelity_token(v, _per_param_catalog(rvol_min=True)) == "matched"
    assert fidelity_token({**v, "overrides": {"entry_mode": "market_on_break"}}, _per_param_catalog()) == "partial"
    # a legacy matched catalog with informational string gaps stays matched
    cat = ExperimentCatalog.model_validate({**CATALOG, "fidelity": {"status": "matched", "gaps": ["note"]}})
    assert cat.fidelity.gaps[0].affects == []


async def test_legacy_catalog_republish_keeps_params_digest(client):  # noqa: F811
    """fidelity_ok is excluded from the params digest: re-publishing the same version with
    the flags added is not a 409."""
    await _publish_catalog(client)
    flagged = {**CATALOG, "params": [{**p, "fidelity_ok": True} for p in CATALOG["params"]]}
    assert (await _publish_catalog(client, flagged)).status_code == 201


async def test_fidelity_bracket_corners_all_agree_or_inconclusive(client, db):  # noqa: F811
    claim = await _queued_claim(client, "e-corners")
    arms_worse = _arms_for(claim, var=0.05)
    corners = {CORNERS[0]: _arms_for(claim), CORNERS[1]: _arms_for(claim), CORNERS[2]: arms_worse}
    r = await client.post("/v1/experiments/e-corners/runner-result", json=_corner_result(claim, corners),
                          headers=H(RUNNER_TOK))
    body = r.json()
    assert r.status_code == 201, body
    assert body["verdict"] == "INCONCLUSIVE" and body["status"] == "EVALUATED"
    assert body["evaluation"]["reasons"][0].startswith("fidelity-bracket-sensitive: ")
    assert body["evaluation"]["corner_sensitivity"] == "fidelity-bracket-sensitive"
    assert set(body["mode_verdicts"]) == set(CORNERS)
    counts = await experiment_outcome_counts(db)
    assert counts["fidelity_bracket_sensitive"] == 1 and counts["ambiguity_sensitive"] == 0
    item = (await client.get("/v1/experiments", headers=H(READ_TOK))).json()["items"][0]
    assert item["sensitivity"] == "fidelity-bracket-sensitive"


async def test_corner_payload_rules(client):  # noqa: F811
    claim = await _queued_claim(client, "e-corner-rules")
    arms = _arms_for(claim)
    for modes in ({CORNERS[0]: arms},                                        # < 2 corners
                  {CORNERS[0]: _arms_for(claim, var=0.2), CORNERS[1]: _arms_for(claim, var=0.3)},  # arms not a corner
                  {f"c{i}": arms for i in range(17)}):                         # > 16 corners
        r = await client.post("/v1/experiments/e-corner-rules/runner-result",
                              json=_corner_result(claim, modes), headers=H(RUNNER_TOK))
        assert r.status_code == 422, r.text
    r = await client.post("/v1/experiments/e-corner-rules/runner-result", json=_corner_result(claim),
                          headers=H(RUNNER_TOK))
    assert r.status_code == 201 and r.json()["verdict"] == "IMPROVED"
    assert r.json()["evaluation"]["corner_sensitivity"] is None


# ── v1.7 forward confirmation ────────────────────────────────────────────────

ALL_PHASES = ["primary", "replication", "forward"]


class _Clock:
    def __init__(self, start: datetime):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, days: int) -> None:
        self.now += timedelta(days=days)


@pytest.fixture
def clock(monkeypatch):
    from alt_agi.storage import experiment_loop
    c = _Clock(datetime(2027, 1, 4, 22, 0, tzinfo=timezone.utc))          # Monday after the close
    monkeypatch.setattr(experiment_loop, "_now", c)
    return c


def _fwd_result(claim: dict, *, base: float, var: float, n: int = 1500, n_oos: int = 450,
                corners: dict | None = None) -> dict:
    dates = claim["trading_dates"]
    ins, oos = dates["in_sample"], dates["out_of_sample"]
    arms = {"baseline": arm(ins, oos, n, n_oos, is_exp=base, oos_exp=base, std=0.2, pattern=0),
            "variant": arm(ins, oos, n, n_oos, is_exp=var, oos_exp=var, std=0.2, pattern=1)}
    return {"claim_id": claim["claim_id"], "engine_ref": ENGINE, "engine_digest": ENGINE_DIGEST,
            "catalog_version": claim["catalog_version"], "baseline_config_hash": "cfg-old",
            "variant_config_hash": "cfg-new", "baseline_digest": BASELINE_DIGEST, "arms": arms,
            "modes": corners or {c: arms for c in CORNERS}, "runtime_seconds": 60.0, "label": "BAR_MODELED",
            "phase": "forward", "live_trades": {"count": 40, "mean_r": 0.01, "source": "alt-backend reader"}}


async def _promoted(client, db, exp_id: str, value: float = 1.5) -> str:  # noqa: F811
    """A merged promotion (PR_OPENED → merged) without running the backtests again."""
    await _publish_catalog(client)
    r = await client.post("/v1/experiments", json=_exp(exp_id, {"overrides": {"rvol_min": value}}),
                          headers=H(RESEARCH_TOK))
    assert r.status_code == 201, r.text
    pr = f"https://github.com/o/alt-backend/pull/{abs(hash(exp_id)) % 10000}"
    await db.run_async(lambda: db._db.execute(
        "UPDATE experiment_lifecycle SET status='PR_OPENED', pr_url=? WHERE experiment_id=?", [pr, exp_id]))
    r = await client.post(f"/v1/experiments/{exp_id}/promotion-status", json={"pr_url": pr, "state": "merged"},
                          headers=H(PROMOTER_TOK))
    assert r.json()["status"] == "MONITORING" and r.json()["promoted"] is True
    return pr


async def test_forward_full_cycle_to_reverted(client, db, clock):  # noqa: F811
    """promote → merged → MONITORING → forward claim (informational before min days) → WORSE
    at every corner after >= 60 trading days → REVERSAL_PROPOSED → revert PR → merged → REVERTED."""
    claim = await _queued_claim(client, "e-fwd")
    r = await client.post("/v1/experiments/e-fwd/runner-result", json=_corner_result(claim), headers=H(RUNNER_TOK))
    rep = await _claim(client, ALL_PHASES)
    r = await client.post("/v1/experiments/e-fwd/runner-result", json=_corner_result(rep), headers=H(RUNNER_TOK))
    assert r.json()["status"] == "PROMOTABLE"
    pr = "https://github.com/rrbanda/alt-backend/pull/77"
    await client.post("/v1/experiments/e-fwd/promotion-pr", json={"pr_url": pr}, headers=H(PROMOTER_TOK))
    r = await client.post("/v1/experiments/e-fwd/promotion-status", json={"pr_url": pr, "state": "merged"},
                          headers=H(PROMOTER_TOK))
    assert r.json()["status"] == "MONITORING"
    r = await client.post("/v1/experiments/e-fwd/promotion-status", json={"pr_url": pr, "state": "merged"},
                          headers=H(PROMOTER_TOK))
    assert r.json() == {"created": False, "status": "MONITORING", "promoted": True, "experiment_id": "e-fwd"}
    spec = (await client.get("/v1/experiments/e-fwd", headers=H(READ_TOK))).json()["spec"]
    assert spec["promoted_at"].startswith("2027-01-04")
    assert spec["forward_state"]["old_values"] == {"rvol_min": 1.0}
    assert spec["forward_state"]["new_values"] == {"rvol_min": 1.5}
    # the admin override can no longer reject a merged change
    r = await client.post("/v1/experiments/e-fwd/promotion", json={"decision": "REJECTED", "reference": "x"},
                          headers=H(ADMIN_TOK))
    assert r.status_code == 409
    assert await _claim(client, ALL_PHASES) is None                       # window starts the next session

    # ~30 trading days later: forward claim, informational only (< 60 days)
    clock.advance(45)
    fwd = await _claim(client, ALL_PHASES)
    assert fwd["phase"] == "forward" and fwd["window"]["start"] == "2027-01-05"
    assert fwd["baseline"]["overrides"] == {"rvol_min": 1.0} and fwd["variant"]["overrides"] == {"rvol_min": 1.5}
    assert fwd["catalog_version"] == CATALOG["catalog_version"] and fwd["forward"]["informational"] is True
    days1 = fwd["window"]["trading_days"]
    assert 20 <= days1 < 60
    assert await _claim(client, ALL_PHASES) is None                       # one active forward claim at a time
    r = await client.post("/v1/experiments/e-fwd/runner-result", json=_fwd_result(fwd, base=0.3, var=0.0),
                          headers=H(RUNNER_TOK))
    body = r.json()
    assert r.status_code == 201, body
    assert body["verdict"] == "WORSE" and body["status"] == "MONITORING"
    assert body["forward"]["actionable"] is False and body["forward"]["transition"] is None
    assert body["result_id"] == f"e-fwd-forward-{fwd['window']['end']}"

    # cadence: fewer than 20 new trading days → nothing due
    clock.advance(20)
    assert await _claim(client, ALL_PHASES) is None
    # >= 60 trading days since promotion: WORSE at every corner → REVERSAL_PROPOSED
    clock.advance(35)
    fwd = await _claim(client, ALL_PHASES)
    assert fwd["phase"] == "forward" and fwd["window"]["trading_days"] >= 60
    assert fwd["window"]["start"] == "2027-01-05"             # cumulative since the promotion
    r = await client.post("/v1/experiments/e-fwd/runner-result", json=_fwd_result(fwd, base=0.3, var=0.0),
                          headers=H(RUNNER_TOK))
    body = r.json()
    assert body["status"] == "REVERSAL_PROPOSED" and body["forward"]["transition"] == "REVERSAL_PROPOSED"
    assert set(body["mode_verdicts"].values()) == {"WORSE"}
    res = (await client.get("/v1/experiments/e-fwd", headers=H(READ_TOK))).json()["results"]
    fwd_res = [x["result"] for x in res if x["result"].get("phase") == "forward"]
    assert len(fwd_res) == 2 and fwd_res[0]["live_trades"]["count"] == 40
    ExperimentResult.model_validate({**fwd_res[0], "recorded_at": "2027-01-01T00:00:00Z"})

    rev = (await client.get("/v1/experiments/reversals", headers=H(READ_TOK))).json()["items"]
    assert [i["experiment_id"] for i in rev] == ["e-fwd"]
    item = rev[0]
    assert item["revert_to"] == {"rvol_min": 1.0} and item["promoted_values"] == {"rvol_min": 1.5}
    assert item["marker"] == "alt-agi-experiment-revert: e-fwd" and item["promotion_pr_url"] == pr
    assert item["forward_result"]["evaluation"]["verdict"] == "WORSE" and len(item["forward_history"]) == 2

    # revert PR: promoter only, distinct from the promotion PR, idempotent
    revert = "https://github.com/rrbanda/alt-backend/pull/91"
    for tok in (RUNNER_TOK, HERMES_TOK, ADMIN_TOK):
        assert (await client.post("/v1/experiments/e-fwd/reversal-pr", json={"pr_url": revert},
                                  headers=H(tok))).status_code == 403
    assert (await client.post("/v1/experiments/e-fwd/reversal-pr", json={"pr_url": pr},
                              headers=H(PROMOTER_TOK))).status_code == 409
    assert (await client.post("/v1/experiments/e-fwd/reversal-pr", json={"pr_url": revert},
                              headers=H(PROMOTER_TOK))).status_code == 201
    assert (await client.post("/v1/experiments/e-fwd/reversal-pr", json={"pr_url": revert},
                              headers=H(PROMOTER_TOK))).status_code == 200
    r = await client.post("/v1/experiments/e-fwd/reversal-status", json={"pr_url": revert, "state": "merged"},
                          headers=H(PROMOTER_TOK))
    assert r.json()["status"] == "REVERTED"
    r = await client.post("/v1/experiments/e-fwd/reversal-status", json={"pr_url": revert, "state": "merged"},
                          headers=H(PROMOTER_TOK))
    assert r.json()["created"] is False
    assert (await client.get("/v1/experiments/reversals", headers=H(READ_TOK))).json()["items"] == []
    clock.advance(60)
    assert await _claim(client, ALL_PHASES) is None                       # REVERTED is never monitored again
    counts = await experiment_outcome_counts(db)
    assert counts["promoted"] == 1 and counts["reverted"] == 1 and counts["forward_confirmed"] == 0
    assert counts["monitoring"] == 0


async def test_forward_confirmed_lower_cadence_and_value(client, db, clock, monkeypatch):  # noqa: F811
    from alt_agi.agent_tier.value import experiment_outcomes
    await _promoted(client, db, "e-fc")
    clock.advance(100)
    fwd = await _claim(client, ALL_PHASES)
    assert fwd["window"]["trading_days"] >= 60
    r = await client.post("/v1/experiments/e-fc/runner-result", json=_fwd_result(fwd, base=0.0, var=0.3),
                          headers=H(RUNNER_TOK))
    assert r.json()["verdict"] == "IMPROVED" and r.json()["status"] == "FORWARD_CONFIRMED", r.text
    clock.advance(30)                                         # ~20 trading days < confirmed cadence (60)
    assert await _claim(client, ALL_PHASES) is None
    clock.advance(70)
    fwd = await _claim(client, ALL_PHASES)
    assert fwd is not None and fwd["phase"] == "forward"
    # a later NO_EFFECT keeps it confirmed
    r = await client.post("/v1/experiments/e-fc/runner-result", json=_fwd_result(fwd, base=0.1, var=0.1),
                          headers=H(RUNNER_TOK))
    assert r.json()["verdict"] == "NO_EFFECT" and r.json()["status"] == "FORWARD_CONFIRMED", r.text
    out = await experiment_outcomes(db)
    assert out["experiments_forward_confirmed"] == 1 and out["experiments_reverted"] == 0


async def test_forward_no_effect_negative_delta_keeps_monitoring(client, db, clock):  # noqa: F811
    await _promoted(client, db, "e-ne")
    clock.advance(100)
    fwd = await _claim(client, ALL_PHASES)
    r = await client.post("/v1/experiments/e-ne/runner-result", json=_fwd_result(fwd, base=0.11, var=0.10),
                          headers=H(RUNNER_TOK))
    assert r.json()["verdict"] == "NO_EFFECT" and r.json()["status"] == "MONITORING", r.text
    assert r.json()["forward"]["transition"] is None


async def test_forward_corner_disagreement_or_provisional_never_reverses(client, db, clock):  # noqa: F811
    await _promoted(client, db, "e-fp")
    clock.advance(100)
    fwd = await _claim(client, ALL_PHASES)
    body = _fwd_result(fwd, base=0.3, var=0.0)
    flat = _fwd_result(fwd, base=0.1, var=0.1)["arms"]
    body["modes"] = {CORNERS[0]: body["arms"], CORNERS[1]: flat}
    r = await client.post("/v1/experiments/e-fp/runner-result", json=body, headers=H(RUNNER_TOK))
    assert r.json()["verdict"] == "INCONCLUSIVE" and r.json()["status"] == "MONITORING"
    clock.advance(30)
    fwd = await _claim(client, ALL_PHASES)
    r = await client.post("/v1/experiments/e-fp/runner-result",
                          json={**_fwd_result(fwd, base=0.3, var=0.0), "engine_digest": None},
                          headers=H(RUNNER_TOK))
    assert r.json()["verdict"] == "WORSE" and r.json()["provisional"] is True
    assert r.json()["status"] == "MONITORING" and r.json()["forward"]["actionable"] is False


async def test_reversal_closed_resumes_monitoring(client, db, clock):  # noqa: F811
    await _promoted(client, db, "e-rc")
    clock.advance(100)
    fwd = await _claim(client, ALL_PHASES)
    await client.post("/v1/experiments/e-rc/runner-result", json=_fwd_result(fwd, base=0.3, var=0.0),
                      headers=H(RUNNER_TOK))
    revert = "https://github.com/o/alt-backend/pull/501"
    r = await client.post("/v1/experiments/e-rc/reversal-status", json={"pr_url": revert, "state": "closed"},
                          headers=H(PROMOTER_TOK))
    assert r.status_code == 409                                # no revert PR recorded yet
    await client.post("/v1/experiments/e-rc/reversal-pr", json={"pr_url": revert}, headers=H(PROMOTER_TOK))
    r = await client.post("/v1/experiments/e-rc/reversal-status", json={"pr_url": revert, "state": "closed"},
                          headers=H(PROMOTER_TOK))
    assert r.json()["status"] == "MONITORING"
    r = await client.post("/v1/experiments/e-rc/reversal-status", json={"pr_url": revert, "state": "closed"},
                          headers=H(PROMOTER_TOK))
    assert r.json()["created"] is False and r.json()["status"] == "MONITORING"
    clock.advance(30)
    assert (await _claim(client, ALL_PHASES))["phase"] == "forward"       # monitoring resumed


async def test_forward_failures_skip_the_window_after_max_attempts(client, db, clock):  # noqa: F811
    await _promoted(client, db, "e-ff")
    clock.advance(100)
    for attempt in range(settings.EXPERIMENT_MAX_ATTEMPTS):
        fwd = await _claim(client, ALL_PHASES)
        assert fwd["phase"] == "forward" and fwd["attempt"] == attempt + 1
        r = await client.post("/v1/experiments/e-ff/runner-failure",
                              json={"claim_id": fwd["claim_id"], "error": "bars download failed"},
                              headers=H(RUNNER_TOK))
        assert r.json()["status"] == "MONITORING" and r.json()["phase"] == "forward"
    assert await _claim(client, ALL_PHASES) is None                       # window skipped until the next cycle
    spec = (await client.get("/v1/experiments/e-ff", headers=H(READ_TOK))).json()["spec"]
    assert "exhausted" in spec["forward_state"]["last_error"]
    # an expired forward claim is swept the same way (status unchanged)
    clock.advance(30)
    fwd = await _claim(client, ALL_PHASES)
    clock.advance(2)
    r = await client.post("/v1/experiments/e-ff/runner-result", json=_fwd_result(fwd, base=0.3, var=0.0),
                          headers=H(RUNNER_TOK))
    assert r.status_code == 409
    spec = (await client.get("/v1/experiments/e-ff", headers=H(READ_TOK))).json()["spec"]
    assert spec["status"] == "MONITORING"


async def test_client_cannot_squat_forward_result_ids(client):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-sq"), headers=H(RESEARCH_TOK))
    r = await client.post("/v1/experiments/e-sq/results",
                          json={"result_id": "x-forward-2027-01-04", "source_type": "HISTORICAL_REPLAY"},
                          headers=H(RESEARCH_TOK))
    assert r.status_code == 422 and "reserved" in r.text


async def test_migration_16_upgrades_a_version_15_file(monkeypatch):
    """A real version-15 file with a PROMOTED experiment upgrades to 16: forward columns added,
    PROMOTED → MONITORING with promoted_at = the decision time; idempotent."""
    import duckdb

    from alt_agi.storage import duckdb_database as dd
    conn = duckdb.connect(":memory:")
    with monkeypatch.context() as m:
        m.setattr(dd, "MIGRATIONS", [x for x in dd.MIGRATIONS if x[0] <= 15])
        m.setattr(dd, "LATEST_SCHEMA_VERSION", 15)
        assert dd.apply_schema(conn) == 15
    for eid, status in (("p1", "PROMOTED"), ("q1", "NOT_RUNNABLE")):
        conn.execute("INSERT INTO experiments VALUES (?, 'h', '{}', now(), now(), ?)", [eid, "d-" + eid])
        conn.execute("INSERT INTO experiment_lifecycle (experiment_id, status, attempts, decided_at, created_at, "
                     "updated_at) VALUES (?, ?, 0, TIMESTAMPTZ '2026-12-10 21:00:00+00', now(), now())",
                     [eid, status])
    cols = {r[0] for r in conn.execute("SELECT column_name FROM information_schema.columns "
                                       "WHERE table_name='experiment_lifecycle'").fetchall()}
    assert "promoted_at" not in cols
    assert dd.apply_schema(conn) == dd.LATEST_SCHEMA_VERSION
    rows = dict(conn.execute("SELECT experiment_id, status FROM experiment_lifecycle").fetchall())
    assert rows == {"p1": "MONITORING", "q1": "NOT_RUNNABLE"}
    promoted_at = conn.execute("SELECT promoted_at FROM experiment_lifecycle WHERE experiment_id='p1'").fetchone()[0]
    assert promoted_at.astimezone(timezone.utc) == datetime(2026, 12, 10, 21, 0, tzinfo=timezone.utc)
    dd.MIGRATIONS[-1][2](conn)                                 # idempotent
    assert dd.apply_schema(conn) == dd.LATEST_SCHEMA_VERSION
    conn.close()


async def test_forward_claims_only_for_runners_that_declare_forward(client, db, clock):  # noqa: F811
    """A runner without "forward" in its phases (or without a body — today's runner) never
    gets a forward claim, and the due window keeps its attempts."""
    await _promoted(client, db, "e-cap")
    await client.post("/v1/experiments", json=_exp("e-cap-q", {"overrides": {"rvol_min": 2.5}}),
                      headers=H(RESEARCH_TOK))
    clock.advance(100)                                          # forward window is due
    got = await _claim(client)                                  # no body: primary/replication only
    assert got["phase"] == "primary" and got["experiment"]["experiment_id"] == "e-cap-q"
    assert await _claim(client) is None
    assert await _claim(client, ["primary", "replication"]) is None
    spec = (await client.get("/v1/experiments/e-cap", headers=H(READ_TOK))).json()["spec"]
    assert spec["status"] == "MONITORING" and spec["phase"] != "forward"
    assert not spec["forward_state"].get("attempts") and spec["forward_state"].get("checked_through") is None
    fwd = await _claim(client, ["forward"])                     # a capable runner still gets the window
    assert fwd["phase"] == "forward" and fwd["attempt"] == 1 and fwd["window"]["trading_days"] >= 60


async def test_forward_only_runner_gets_no_queued_work(client):  # noqa: F811
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-fo", {"overrides": {"rvol_min": 1.5}}), headers=H(RESEARCH_TOK))
    assert await _claim(client, ["forward"]) is None
    assert (await _claim(client, ["primary"]))["phase"] == "primary"


@pytest.mark.parametrize("body", [{"phases": []}, {"phases": ["backtest"]}, {"phases": "primary"},
                                  {"phase": ["primary"]}, ["primary"]])
async def test_claim_phases_body_validated(client, body):  # noqa: F811
    r = await client.post("/v1/experiments/claim", json=body, headers=H(RUNNER_TOK))
    assert r.status_code == 422, r.text


# ── review round: forward baseline backfill, WORSE trade minimums, required corners ──

async def test_migrated_promoted_row_forward_claim_carries_old_value(client, db, clock):  # noqa: F811
    """A row PROMOTED before v1.7 (status PROMOTED, no forward state) is migrated by migration
    16 with old/new values taken from its catalog version; its forward baseline is the old value."""
    from alt_agi.storage.migrations.m0016_forward_confirmation import apply as migration_forward_confirmation
    await _publish_catalog(client)
    await client.post("/v1/experiments", json=_exp("e-mig", {"overrides": {"rvol_min": 1.5}}),
                      headers=H(RESEARCH_TOK))
    past = clock.now - timedelta(days=100)
    await db.run_async(lambda: db._db.execute(
        "UPDATE experiment_lifecycle SET status='PROMOTED', pr_url='https://github.com/o/r/pull/3', "
        "decided_at=?, promoted_at=NULL, forward_state=NULL WHERE experiment_id='e-mig'", [past]))
    # the deployed catalog now holds the promoted value as `current` (published later)
    clock.advance(1)
    await _publish_catalog(client, {**CATALOG, "catalog_version": "sha256-cat-dep1",
                                    "params": [{**CATALOG["params"][0], "current": 1.5}, *CATALOG["params"][1:]]})
    await db.run_async(lambda: migration_forward_confirmation(db._db))
    spec = (await client.get("/v1/experiments/e-mig", headers=H(READ_TOK))).json()["spec"]
    assert spec["status"] == "MONITORING"
    assert spec["forward_state"]["old_values"] == {"rvol_min": 1.0}
    assert spec["forward_state"]["new_values"] == {"rvol_min": 1.5}
    fwd = await _claim(client, ALL_PHASES)
    assert fwd["phase"] == "forward" and fwd["experiment"]["experiment_id"] == "e-mig"
    assert fwd["baseline"]["overrides"] == {"rvol_min": 1.0} and fwd["variant"]["overrides"] == {"rvol_min": 1.5}
    assert fwd["forward"]["catalog_current"] == {"rvol_min": 1.5}


def test_migration_16_backfills_forward_values_from_catalog(monkeypatch):
    import duckdb

    from alt_agi.storage import duckdb_database as dd
    conn = duckdb.connect(":memory:")
    with monkeypatch.context() as m:
        m.setattr(dd, "MIGRATIONS", [x for x in dd.MIGRATIONS if x[0] <= 15])
        m.setattr(dd, "LATEST_SCHEMA_VERSION", 15)
        dd.apply_schema(conn)
    conn.execute("INSERT INTO experiment_catalogs VALUES ('d1', 'sha256-cat-0001', 'p', ?, 'r', now(), now())",
                 [json.dumps(CATALOG)])
    for eid, version in (("p-ok", "sha256-cat-0001"), ("p-nocat", "sha256-cat-gone")):
        conn.execute("INSERT INTO experiments VALUES (?, 'h', '{}', now(), now(), ?)", [eid, "d-" + eid])
        conn.execute("INSERT INTO experiment_lifecycle (experiment_id, status, variant, catalog_version, attempts, "
                     "decided_at, created_at, updated_at) VALUES (?, 'PROMOTED', ?, ?, 0, now(), now(), now())",
                     [eid, json.dumps({"base_preset": "production", "overrides": {"rvol_min": 1.5}}), version])
    assert dd.apply_schema(conn) == dd.LATEST_SCHEMA_VERSION
    fs = {r[0]: json.loads(r[1]) for r in conn.execute(
        "SELECT experiment_id, forward_state FROM experiment_lifecycle").fetchall()}
    assert fs["p-ok"]["old_values"] == {"rvol_min": 1.0} and fs["p-ok"]["new_values"] == {"rvol_min": 1.5}
    assert fs["p-nocat"]["old_values"] == {}              # unknown baseline → the forward claim refuses
    conn.close()


async def test_monitoring_without_old_values_is_flagged_not_claimed(client, db, clock):  # noqa: F811
    await _promoted(client, db, "e-nob")
    await db.run_async(lambda: db._db.execute(
        "UPDATE experiment_lifecycle SET forward_state=? WHERE experiment_id='e-nob'",
        [json.dumps({"new_values": {"rvol_min": 1.5}})]))
    clock.advance(100)
    assert await _claim(client, ALL_PHASES) is None
    spec = (await client.get("/v1/experiments/e-nob", headers=H(READ_TOK))).json()["spec"]
    assert spec["status"] == "MONITORING" and spec["phase"] != "forward"
    assert spec["forward_state"]["baseline_unknown"].startswith("forward baseline unknown")
    assert spec["status_reasons"][0].startswith("forward baseline unknown")
    # partial old values (a promoted param without one) are refused the same way
    await db.run_async(lambda: db._db.execute(
        "UPDATE experiment_lifecycle SET forward_state=? WHERE experiment_id='e-nob'",
        [json.dumps({"new_values": {"rvol_min": 1.5, "dead_zone": None}, "old_values": {"rvol_min": 1.0}})]))
    assert await _claim(client, ALL_PHASES) is None
    spec = (await client.get("/v1/experiments/e-nob", headers=H(READ_TOK))).json()["spec"]
    assert "dead_zone" in spec["forward_state"]["baseline_unknown"]


async def test_forward_worse_on_few_trades_never_proposes_reversal(client, db, clock):  # noqa: F811
    await _promoted(client, db, "e-few")
    clock.advance(100)
    fwd = await _claim(client, ALL_PHASES)
    r = await client.post("/v1/experiments/e-few/runner-result",
                          json=_fwd_result(fwd, base=0.6, var=-0.4, n=150, n_oos=40), headers=H(RUNNER_TOK))
    body = r.json()
    assert r.status_code == 201, body
    assert body["verdict"] == "INCONCLUSIVE" and body["status"] == "MONITORING"
    assert body["evaluation"]["checks"]["significant"] and not body["evaluation"]["checks"]["enough_trades"]
    assert body["forward"]["transition"] is None


async def test_required_corners_must_be_covered(client):  # noqa: F811
    await _publish_catalog(client, {**CATALOG, "required_corners": list(CORNERS)})
    got = (await client.get("/v1/experiments/catalog", headers=H(READ_TOK))).json()
    assert got["catalog"]["required_corners"] == list(CORNERS)
    await client.post("/v1/experiments", json=_exp("e-req", {"overrides": {"rvol_min": 1.5}}), headers=H(RESEARCH_TOK))
    claim = await _claim(client)
    assert claim["required_corners"] == list(CORNERS)
    arms = _arms_for(claim)
    for modes in ({CORNERS[0]: arms, CORNERS[1]: arms},                          # one required corner missing
                  {"conservative": arms, "optimistic": arms}):                   # other corner set
        r = await client.post("/v1/experiments/e-req/runner-result", json=_corner_result(claim, modes),
                              headers=H(RUNNER_TOK))
        assert r.status_code == 422 and "required_corners" in r.text
    r = await client.post("/v1/experiments/e-req/runner-result", json=_result(claim, modes=None), headers=H(RUNNER_TOK))
    assert r.status_code == 422                                                  # no modes at all
    extra = {**{c: arms for c in CORNERS}, "amb=optimistic|fill=touch|exit=stop_first": arms}
    r = await client.post("/v1/experiments/e-req/runner-result", json=_corner_result(claim, extra),
                          headers=H(RUNNER_TOK))
    assert r.status_code == 201 and r.json()["verdict"] == "IMPROVED"


@pytest.mark.parametrize("req", [["only-one"], ["a", "a"], ["ok", "bad name!"]])
async def test_invalid_required_corners_422(client, req):  # noqa: F811
    r = await client.put("/v1/experiments/catalog", json={**CATALOG, "required_corners": req}, headers=H(RUNNER_TOK))
    assert r.status_code == 422


async def test_each_variant_on_the_same_window_raises_the_bar_for_improved(client, db):  # noqa: F811
    """Multiple testing: the IMPROVED level is max_p / (variants evaluated on this primary window)."""
    await _publish_catalog(client)
    for exp_id, value in (("e-t1", 1.5), ("e-t2", 2.0), ("e-t3", 2.5), ("e-t4", 1.25)):
        r = await client.post("/v1/experiments", json=_exp(exp_id, {"overrides": {"rvol_min": value}}),
                              headers=H(RESEARCH_TOK))
        assert r.status_code == 201, r.text
    seen = []
    verdicts = []
    for _ in range(4):
        claim = await _claim(client, ["primary"])
        exp_id = claim["experiment"]["experiment_id"]
        r = await client.post(f"/v1/experiments/{exp_id}/runner-result", json=_result(claim),
                              headers=H(RUNNER_TOK))
        assert r.status_code in (200, 201), r.text
        got = (await client.get(f"/v1/experiments/{exp_id}", headers=H(READ_TOK))).json()
        th = got["results"][0]["result"]["evaluation"]["thresholds"]
        seen.append((th["trials"], th["improved_max_p"], th["trial_correction"]))
        verdicts.append(r.json()["verdict"])
    assert seen == [(1, settings.EXPERIMENT_MAX_P, "bonferroni"),
                    (2, pytest.approx(settings.EXPERIMENT_MAX_P / 2), "bonferroni"),
                    (3, pytest.approx(settings.EXPERIMENT_MAX_P / 3), "bonferroni"),
                    (4, pytest.approx(settings.EXPERIMENT_MAX_P / 4), "bonferroni")]  # fmt: skip
    # identical evidence (paired p = 0.0127): IMPROVED as one of three trials, not as the fourth (0.05/4 = 0.0125)
    assert verdicts == ["IMPROVED", "IMPROVED", "IMPROVED", "INCONCLUSIVE"]
