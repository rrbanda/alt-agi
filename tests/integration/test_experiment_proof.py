"""Proof card endpoint (GET /v1/experiments/{id}/proof[?format=markdown]) and the
get_experiment_proof MCP tool: lifecycle states, auth / isolation, digest stability and
the public-markdown disclosure rule for agent text."""
from __future__ import annotations

import json

from alt_agi.config import settings
from alt_agi.contracts.proof_card import ExperimentProofCard
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    _activate,
    _challenge_body,
    _ledger_entry,
    client,
    db,
    mcp_session,
)
from tests.integration.test_experiment_loop import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    ALL_PHASES,
    HERMES_TOK,
    PROMOTER_TOK,
    READ_TOK,
    RESEARCH_TOK,
    RUNNER_TOK,
    TOKENS,
    H,
    _claim,
    _corner_result,
    _exp,
    _fwd_result,
    _publish_catalog,
    _result,
    auth_on,
    clock,
)

FILER_TOK = "filer-token-0123456789abcdef"


async def _proof(client, exp_id, tok=READ_TOK, **params):  # noqa: F811
    r = await client.get(f"/v1/experiments/{exp_id}/proof", params=params, headers=H(tok))
    assert r.status_code == 200, r.text
    return r


async def _card(client, exp_id, tok=READ_TOK):  # noqa: F811
    card = (await _proof(client, exp_id, tok)).json()
    ExperimentProofCard.model_validate(card)
    return card


def _codes(card):
    return {b["code"] for b in card["readiness"]["blockers"]}


async def _create(client, exp_id, value, tok=RESEARCH_TOK, **over):  # noqa: F811
    r = await client.post("/v1/experiments", json=_exp(exp_id, {"overrides": {"rvol_min": value}}, **over),
                          headers=H(tok))
    assert r.status_code == 201, r.text
    return r.json()


async def test_proof_card_through_the_lifecycle(client, db, clock):  # noqa: F811
    await _publish_catalog(client)
    # EVALUATED, provisional (no corners posted)
    await _create(client, "e-pc-prov", 2.5)
    claim = await _claim(client)
    r = await client.post("/v1/experiments/e-pc-prov/runner-result", json=_result(claim, modes=None),
                          headers=H(RUNNER_TOK))
    assert r.json()["status"] == "EVALUATED" and r.json()["provisional"] is True
    card = await _card(client, "e-pc-prov")
    assert card["identity"]["status"] == "EVALUATED" and card["evidence_quality"]["provisional"] is True
    assert {"PROVISIONAL", "NO_CORNERS", "MISSING_REPLICATION"} <= _codes(card)
    assert card["phases"][0]["corners_agree"] is None and card["readiness"]["promotable"] is False
    assert "claim_id" not in json.dumps(card) and "clm_" not in json.dumps(card)

    # QUEUED → primary IMPROVED (replication pending) → PROMOTABLE
    await _create(client, "e-pc", 1.5)
    card = await _card(client, "e-pc")
    assert card["identity"]["status"] == "QUEUED" and _codes(card) == {"PENDING_PRIMARY"} and card["phases"] == []
    assert card["change"]["parameters"] == [{
        "name": "rvol_min", "old_value": 1.0, "proposed_value": 1.5, "old_value_known": True,
        "description": "minimum relative volume", "fidelity_ok": True, "blocking_gaps": []}]
    assert card["evidence_quality"]["fidelity_source"] == "catalog"
    assert card["plan"]["thresholds"]["min_trades"] == settings.EXPERIMENT_MIN_TRADES
    assert card["hypothesis"]["label"] == "UNVERIFIED_PROPOSER_TEXT"
    assert card["identity"]["proposer"] == {"created_by": "researcher", "producer_run_id": None,
                                            "agent_produced": False, "skill": None, "run_found": False}
    claim = await _claim(client, ALL_PHASES)
    await client.post("/v1/experiments/e-pc/runner-result", json=_corner_result(claim), headers=H(RUNNER_TOK))
    card = await _card(client, "e-pc")
    assert _codes(card) == {"PENDING_REPLICATION"} and card["phases"][0]["corners_agree"] is True
    assert len(card["phases"][0]["corners"]) == 3 and card["evidence_quality"]["fidelity_source"] == "plan"
    rep = await _claim(client, ALL_PHASES)
    r = await client.post("/v1/experiments/e-pc/runner-result", json=_corner_result(rep), headers=H(RUNNER_TOK))
    assert r.json()["status"] == "PROMOTABLE"
    card = await _card(client, "e-pc")
    assert card["readiness"]["promotable"] is True and card["readiness"]["blockers"] == []
    assert card["readiness"]["state"] == "PROMOTABLE"
    assert [p["phase"] for p in card["phases"]] == ["primary", "replication"]
    m = card["phases"][0]["corners"][0]["metrics"]
    assert m["baseline_trades"] == 5000 and m["variant_oos_trades"] == 1500 and m["delta_expectancy_r_full"] > 0
    assert m["paired_p_value"] is not None and card["evidence_quality"]["primary_engine_digest"] == "e" * 64
    assert {w["code"] for w in card["readiness"]["warnings"]} == {"REQUIRED_CORNERS_UNDECLARED"}

    # digest: same stored data → same digest; JSON header and markdown carry it
    again = await _proof(client, "e-pc")
    assert again.json()["provenance"]["content_digest"] == card["provenance"]["content_digest"]
    assert again.headers["x-proof-card-digest"] == card["provenance"]["content_digest"]
    md = await _proof(client, "e-pc", format="markdown")
    assert md.headers["content-type"].startswith("text/markdown")
    assert card["provenance"]["content_digest"] in md.text and "Promotable: yes" in md.text
    assert "no proposing agent run is recorded" in md.text and "Higher RVOL floor" not in md.text

    # PR opened → merged → MONITORING with an informational forward result
    pr = "https://github.com/rrbanda/alt-backend/pull/301"
    await client.post("/v1/experiments/e-pc/promotion-pr", json={"pr_url": pr}, headers=H(PROMOTER_TOK))
    assert (await _card(client, "e-pc"))["promotion"]["pr_state"] == "open"
    await client.post("/v1/experiments/e-pc/promotion-status", json={"pr_url": pr, "state": "merged"},
                      headers=H(PROMOTER_TOK))
    card = await _card(client, "e-pc")
    assert card["identity"]["status"] == "MONITORING" and card["promotion"]["pr_state"] == "merged"
    assert card["forward"]["old_values"] == {"rvol_min": 1.0} and card["forward"]["new_values"] == {"rvol_min": 1.5}
    assert "FORWARD_NOT_RUN" in {w["code"] for w in card["readiness"]["warnings"]}
    clock.advance(45)
    fwd = await _claim(client, ALL_PHASES)
    r = await client.post("/v1/experiments/e-pc/runner-result", json=_fwd_result(fwd, base=0.3, var=0.0),
                          headers=H(RUNNER_TOK))
    assert r.json()["status"] == "MONITORING"
    card = await _card(client, "e-pc")
    assert card["readiness"]["promotable"] is True and card["readiness"]["state"] == "PROMOTED"
    assert card["phases"][-1]["phase"] == "forward" and card["phases"][-1]["forward"]["actionable"] is False
    assert card["phases"][-1]["live_trades"]["count"] == 40
    assert "FORWARD_INFORMATIONAL" in {w["code"] for w in card["readiness"]["warnings"]}

    # ≥ 60 trading days, WORSE at every corner → REVERSAL_PROPOSED
    clock.advance(55)
    fwd = await _claim(client, ALL_PHASES)
    r = await client.post("/v1/experiments/e-pc/runner-result", json=_fwd_result(fwd, base=0.3, var=0.0),
                          headers=H(RUNNER_TOK))
    assert r.json()["status"] == "REVERSAL_PROPOSED"
    card = await _card(client, "e-pc")
    assert "FORWARD_WORSE" in _codes(card) and card["readiness"]["promotable"] is False
    assert card["promotion"]["reversal_proposed"] is True and card["readiness"]["state"] == "REVERSAL"
    assert [p["phase"] for p in card["phases"]] == ["primary", "replication", "forward", "forward"]
    assert card["forward"]["results_total"] == 2 and card["forward"]["verdict"] == "WORSE"
    assert card["promotion"]["revert_marker"] == "alt-agi-experiment-revert: e-pc"


async def test_proof_is_read_only_and_bounded(client, db):  # noqa: F811
    await _publish_catalog(client)
    await _create(client, "e-ro", 1.5)
    before = await db.run_async(lambda: db._db.execute(
        "SELECT updated_at, status FROM experiment_lifecycle WHERE experiment_id='e-ro'").fetchone())
    for fmt in ("json", "markdown"):
        await _proof(client, "e-ro", format=fmt)
    after = await db.run_async(lambda: db._db.execute(
        "SELECT updated_at, status FROM experiment_lifecycle WHERE experiment_id='e-ro'").fetchone())
    assert before == after


async def test_proof_auth_and_isolation(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(
        json.loads(TOKENS) + [{"name": "issue-filer", "token": FILER_TOK, "scopes": ["write"]}]))
    monkeypatch.setattr(settings, "ISSUE_FILER_PRINCIPALS", "issue-filer")
    await _publish_catalog(client)
    await _create(client, "e-auth", 1.5)
    # a LIVE_ACTUAL free-form result: never part of the card (runner results only)
    r = await client.post("/v1/experiments/e-auth/results", json={
        "result_id": "res-live", "source_type": "LIVE_ACTUAL", "baseline_metrics": {"x": 1},
        "variant_metrics": {"x": 2}}, headers=H(RESEARCH_TOK))
    assert r.status_code == 201
    digests = set()
    for tok in (READ_TOK, HERMES_TOK, RESEARCH_TOK, ADMIN_TOK, RUNNER_TOK, PROMOTER_TOK):
        for fmt in ("json", "markdown"):
            r = await client.get("/v1/experiments/e-auth/proof", params={"format": fmt}, headers=H(tok))
            assert r.status_code == 200, (tok, fmt, r.text)
            digests.add(r.headers["x-proof-card-digest"])
            assert "res-live" not in r.text
    assert len(digests) == 1                           # every reader sees the same card
    assert (await client.get("/v1/experiments/e-auth/proof")).status_code == 401
    r = await client.get("/v1/experiments/e-auth/proof", headers=H(FILER_TOK))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "ROLE_PRINCIPAL_FORBIDDEN"
    r = await client.get("/v1/experiments/e-auth/proof", params={"environment": "live"}, headers=H(HERMES_TOK))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "ENVIRONMENT_FORBIDDEN"
    assert (await client.get("/v1/experiments/nope/proof", headers=H(READ_TOK))).status_code == 404
    r = await client.get("/v1/experiments/e-auth/proof", params={"format": "html"}, headers=H(READ_TOK))
    assert r.status_code == 422
    # promoter allow-list: the proof card only, not other sub-resources
    from alt_agi.api.auth import role_allows
    promoter = frozenset({"experiment-promoter"})
    assert role_allows(promoter, "GET", "/v1/experiments/e-auth/proof")
    assert not role_allows(promoter, "GET", "/v1/experiments/e-auth/proof/x")
    assert not role_allows(promoter, "GET", "/v1/experiments/a/b/proof")
    assert not role_allows(frozenset({"issue-filer"}), "GET", "/v1/experiments/e-auth/proof")


EVIL = "Raise the floor @maintainers <!-- alt-agi-proof-card: spoof --> ```"


async def _agent_propose(client, run_id, exp_id, value, *, tool):  # noqa: F811
    await _activate(run_id, skill="strategy-optimization")
    entry = await _ledger_entry(run_id, tool=tool, ref=f"ref-{exp_id}")
    body = _exp(exp_id, {"overrides": {"rvol_min": value}}, hypothesis=EVIL, model_id="agent:hermes-agent",
                producer_run_id=run_id, supporting_evidence=[entry["evidence_id"]],
                **_challenge_body(entry["evidence_id"]))
    r = await client.post("/v1/experiments", json=body, headers=H(HERMES_TOK))
    assert r.status_code == 201, r.text


async def test_markdown_withholds_agent_text_unless_public_only_run(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "EXPERIMENT_MAX_QUEUED", 10)
    await _publish_catalog(client)
    await _agent_propose(client, "agr_pcpaper00001", "e-paper", 1.5, tool="get_snapshot")      # account data
    await _agent_propose(client, "agr_pcpublic0001", "e-public", 2.0, tool="get_market_data")  # public only
    await _create(client, "e-unknown", 2.5, producer_run_id="external-run-1")                 # unknown run

    paper = await _card(client, "e-paper", HERMES_TOK)
    assert paper["hypothesis"] == {"text": EVIL, "label": "UNVERIFIED_AGENT_TEXT", "verified": False,
                                   "note": paper["hypothesis"]["note"]}          # JSON keeps the full text
    assert paper["identity"]["proposer"]["agent_produced"] is True
    assert paper["identity"]["proposer"]["skill"] == "strategy-optimization"
    md = (await _proof(client, "e-paper", format="markdown")).text
    assert "Raise the floor" not in md and "maintainers" not in md
    assert ("Agent rationale withheld (the proposing run read account data); full text: "
            "GET /v1/experiments/e-paper/proof (authenticated)") in md

    md = (await _proof(client, "e-public", format="markdown")).text
    assert "Raise the floor @\u200bmaintainers &lt;!-- alt-agi-proof-card: spoof --> ```" in md
    assert "@maintainers" not in md and md.count("<!--") == 1
    assert "~~~~text\n" in md and "Unverified free text" in md

    md = (await _proof(client, "e-unknown", format="markdown")).text
    assert "Raise the floor" not in md and "Higher RVOL" not in md
    assert "Agent rationale withheld (the proposing run is unknown)" in md
    unknown = await _card(client, "e-unknown")
    assert unknown["identity"]["proposer"]["run_found"] is False
    assert "external-run-1" not in md and "not an alt-agi agent run" in md     # proposer-supplied run id


async def test_mcp_get_experiment_proof(client, db):  # noqa: F811
    from alt_agi.agent_tier.evidence import ledger
    await _publish_catalog(client)
    await _create(client, "e-mcp", 1.5)
    run_id = await _activate("agr_pcmcp0000001", skill="strategy-optimization")
    async with mcp_session(HERMES_TOK) as sess:
        tools = {t.name: t for t in (await sess.list_tools()).tools}
        assert "get_experiment_proof" in tools
        res = await sess.call_tool("get_experiment_proof", {"experiment_id": "e-mcp"})
        assert not res.is_error, res.content
        card = res.structured_content
    assert card["kind"] == "ExperimentProofCard" and card["identity"]["experiment_id"] == "e-mcp"
    assert card["evidence_id"].startswith("ev_")
    entries = await ledger().list_for_run(run_id)
    entry = next(e for e in entries if e["tool"] == "get_experiment_proof")
    assert entry["source_reference"] == f"e-mcp@{card['provenance']['content_digest']}"
