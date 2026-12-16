"""Record provenance: produced_by is server-assigned from the authenticated principal;
only configured deterministic producers may claim model_id='deterministic'; a producer
may only supersede its own records (admin excepted). Agent-principal rules
(producer_run_id of an active run, advisory-only outputs) are in test_agent_tier.py."""
from __future__ import annotations

import json

import pytest

from alt_agi.config import settings
from tests.integration.test_data_integrity import _intel
from tests.integration.test_security_ops import ADMIN_TOK, H, WRITE_TOK, client  # noqa: F401

PIPE_TOK = "pipeline-token-0123456789abcdef"
RESEARCH_TOK = "research-token-0123456789abcdef"
TOKENS = json.dumps([
    {"name": "pipeline", "token": PIPE_TOK, "scopes": ["write"]},
    {"name": "researcher", "token": RESEARCH_TOK, "scopes": ["write"]},
    {"name": "hermes", "token": WRITE_TOK, "scopes": ["write"]},
    {"name": "operator", "token": ADMIN_TOK, "scopes": ["admin"]},
])


@pytest.fixture(autouse=True)
def tokens(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "API_TOKENS", TOKENS)
    monkeypatch.setattr(settings, "API_TOKEN", "")
    monkeypatch.setattr(settings, "DETERMINISTIC_PRODUCERS", "pipeline")


@pytest.mark.asyncio
async def test_only_pipeline_may_claim_deterministic(client):  # noqa: F811
    r = await client.post("/v1/intelligence", json=_intel("r-agent"), headers=H(WRITE_TOK))
    assert r.status_code == 403
    r = await client.post("/v1/intelligence", json=_intel("r-pipe"), headers=H(PIPE_TOK))
    assert r.status_code == 201


@pytest.mark.asyncio
async def test_produced_by_is_server_assigned(client):  # noqa: F811
    body = _advisory_body("r-h", produced_by="pipeline")   # body value ignored
    assert (await client.post("/v1/intelligence", json=body, headers=H(RESEARCH_TOK))).status_code == 201
    rec = (await client.get("/v1/intelligence/r-h", headers=H(RESEARCH_TOK))).json()
    assert rec["produced_by"] == "researcher"


def _advisory_body(intel_id: str, **over) -> dict:
    body = _intel(intel_id, model_id="llm-x", skill_name="session-debrief",
                  typed_output_type="AdvisoryAnalysis",
                  typed_output={"advisory_only": True, "analysis_kind": "SESSION_DEBRIEF"})
    body.update(over)
    return body


@pytest.mark.asyncio
async def test_agent_cannot_supersede_pipeline_record(client):  # noqa: F811
    assert (await client.post("/v1/intelligence", json=_intel("base"), headers=H(PIPE_TOK))).status_code == 201
    # operational type from a non-deterministic principal: refused outright
    r = await client.post("/v1/intelligence",
                          json=_intel("agent-over", model_id="llm-x", supersedes_id="base"),
                          headers=H(RESEARCH_TOK))
    assert r.status_code == 403
    # the agent principal is refused before supersession is even considered
    r = await client.post("/v1/intelligence",
                          json=_intel("agent-over-2", model_id="llm-x", supersedes_id="base"),
                          headers=H(WRITE_TOK))
    assert r.status_code == 422
    # ownership rule on an advisory record
    adv = _advisory_body("adv-base")
    assert (await client.post("/v1/intelligence", json=adv, headers=H(PIPE_TOK))).status_code == 201
    r = await client.post("/v1/intelligence", json=_advisory_body("adv-over", supersedes_id="adv-base"),
                          headers=H(RESEARCH_TOK))
    assert r.status_code == 422
    assert "may only supersede its own records" in r.text
    # the pipeline can supersede its own record; an admin can supersede (non-operational) anything
    r = await client.post("/v1/intelligence", json=_intel("base-2", supersedes_id="base"), headers=H(PIPE_TOK))
    assert r.status_code == 201
    r = await client.post("/v1/intelligence",
                          json=_advisory_body("op-fix", model_id="operator-correction", supersedes_id="adv-base"),
                          headers=H(ADMIN_TOK))
    assert r.status_code == 201


# ── Finding 1: deploy-day supersession of legacy-owned records ───────────────

async def _set_owner(intel_id: str, owner: str | None) -> None:
    from alt_agi.storage.duckdb_database import get_duck
    db = get_duck()  # via the single-writer executor, never a raw call on the loop thread
    await db.run_async(lambda: db._db.execute(
        "UPDATE intelligence SET produced_by=? WHERE intelligence_id=?", [owner, intel_id]))


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [None, "legacy-api-token", "pipeline-old"])
async def test_pipeline_may_supersede_legacy_and_deterministic_records(client, monkeypatch, owner):  # noqa: F811
    monkeypatch.setattr(settings, "DETERMINISTIC_PRODUCERS", "pipeline,pipeline-old")
    assert (await client.post("/v1/intelligence", json=_intel("legacy-1"), headers=H(PIPE_TOK))).status_code == 201
    await _set_owner("legacy-1", owner)
    r = await client.post("/v1/intelligence", json=_intel("legacy-1-r", supersedes_id="legacy-1"),
                          headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text
    cur = (await client.get("/v1/intelligence", params={"environment": "paper", "strategy_id": "ALT-ORB-01"},
                            headers=H(PIPE_TOK))).json()["items"]
    assert [i["intelligence_id"] for i in cur] == ["legacy-1-r"]


@pytest.mark.asyncio
async def test_non_deterministic_principal_cannot_supersede_legacy_records(client):  # noqa: F811
    assert (await client.post("/v1/intelligence", json=_advisory_body("adv-legacy"),
                              headers=H(PIPE_TOK))).status_code == 201
    await _set_owner("adv-legacy", "legacy-api-token")
    r = await client.post("/v1/intelligence", json=_advisory_body("adv-legacy-r", supersedes_id="adv-legacy"),
                          headers=H(RESEARCH_TOK))
    assert r.status_code == 422
    assert "may only supersede its own records" in r.text


@pytest.mark.asyncio
async def test_idempotent_replay_answered_before_ownership_rule(client):  # noqa: F811
    assert (await client.post("/v1/intelligence", json=_intel("own-a"), headers=H(PIPE_TOK))).status_code == 201
    body = _intel("own-b", supersedes_id="own-a")
    assert (await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))).status_code == 201
    # own-a now belongs to someone the pipeline may not supersede
    await _set_owner("own-a", "researcher")
    r = await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text
    assert r.json()["created"] is False
    # a *different* record superseding own-a is still refused
    r = await client.post("/v1/intelligence", json=_intel("own-c", supersedes_id="own-a"), headers=H(PIPE_TOK))
    assert r.status_code == 422


# ── Finding 2: operational typed outputs only from deterministic producers ───

@pytest.mark.asyncio
async def test_non_deterministic_principal_cannot_publish_public_regime(client):  # noqa: F811
    body = _intel("gpt-regime", source_type="PUBLIC_OBSERVATION", environment="public", model_id="gpt")
    r = await client.post("/v1/intelligence", json=body, headers=H(RESEARCH_TOK))
    assert r.status_code == 403
    assert "operational typed output" in r.text
    # nothing was written / served to any strategy
    r = await client.get("/v1/intelligence/gpt-regime", headers=H(PIPE_TOK))
    assert r.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("tot", ["CatalystAssessment", "CandidateRanking", "PremktScanResult",
                                 "EventCalendar", "EligibilityAssessment", "TradeSignal",
                                 "PositionSizeRecommendation"])
async def test_operational_types_reserved_for_deterministic_producers(client, tot):  # noqa: F811
    body = _intel("op-" + tot, model_id="gpt", typed_output_type=tot, status="INSUFFICIENT_DATA",
                  typed_output=None)
    r = await client.post("/v1/intelligence", json=body, headers=H(RESEARCH_TOK))
    assert r.status_code == 403, r.text
    r = await client.post("/v1/intelligence", json=body, headers=H(ADMIN_TOK))
    assert r.status_code == 403, r.text
    r = await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text


@pytest.mark.asyncio
async def test_market_strategy_id_only_for_market_wide_types(client):  # noqa: F811
    from alt_agi.contracts.core import MARKET_WIDE_STRATEGY_ID
    body = _intel("mkt-cat", source_type="PUBLIC_OBSERVATION", environment="public",
                  typed_output_type="CatalystAssessment", status="INSUFFICIENT_DATA", typed_output=None)
    body["context"] = {**body["context"], "strategy_id": MARKET_WIDE_STRATEGY_ID}
    r = await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))
    assert r.status_code == 422
    assert "reserved" in r.text
    # a PAPER_ACTUAL regime may not claim __market__ either
    body = _intel("mkt-paper")
    body["context"] = {**body["context"], "strategy_id": MARKET_WIDE_STRATEGY_ID}
    assert (await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))).status_code == 422


@pytest.mark.asyncio
async def test_event_calendar_is_market_wide(client):  # noqa: F811
    from alt_agi.contracts.core import MARKET_WIDE_STRATEGY_ID
    body = _intel("ec-1", source_type="PUBLIC_OBSERVATION", environment="public", skill_name="event-calendar",
                  typed_output_type="EventCalendar", status="INSUFFICIENT_DATA", typed_output=None)
    assert (await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))).status_code == 201
    rec = (await client.get("/v1/intelligence/ec-1", headers=H(PIPE_TOK))).json()
    assert rec["context"]["strategy_id"] == MARKET_WIDE_STRATEGY_ID
    items = (await client.get("/v1/intelligence", params={"strategy_id": "OTHER-STRAT",
                                                           "typed_output_type": "EventCalendar"},
                              headers=H(PIPE_TOK))).json()["items"]
    assert [i["intelligence_id"] for i in items] == ["ec-1"]


@pytest.mark.asyncio
async def test_legacy_market_row_of_non_market_type_not_shared(client):  # noqa: F811
    """A __market__ CatalystAssessment written before the write-side rule is not served to
    other strategies (strategy_clause only shares market-wide typed output types)."""
    from alt_agi.contracts.core import MARKET_WIDE_STRATEGY_ID
    body = _intel("old-cat", source_type="PUBLIC_OBSERVATION", environment="public",
                  typed_output_type="CatalystAssessment", status="INSUFFICIENT_DATA", typed_output=None)
    assert (await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))).status_code == 201
    from alt_agi.storage.duckdb_database import get_duck
    db = get_duck()
    await db.run_async(lambda: db._db.execute(
        "UPDATE intelligence SET strategy_id=? WHERE intelligence_id='old-cat'", [MARKET_WIDE_STRATEGY_ID]))
    items = (await client.get("/v1/intelligence", params={"strategy_id": "ALT-ORB-01",
                                                           "typed_output_type": "CatalystAssessment"},
                              headers=H(PIPE_TOK))).json()["items"]
    assert items == []
