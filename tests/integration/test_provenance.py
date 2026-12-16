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
    body = _intel("r-h", model_id="llm-x", produced_by="pipeline")   # body value ignored
    assert (await client.post("/v1/intelligence", json=body, headers=H(RESEARCH_TOK))).status_code == 201
    rec = (await client.get("/v1/intelligence/r-h", headers=H(RESEARCH_TOK))).json()
    assert rec["produced_by"] == "researcher"


@pytest.mark.asyncio
async def test_agent_cannot_supersede_pipeline_record(client):  # noqa: F811
    assert (await client.post("/v1/intelligence", json=_intel("base"), headers=H(PIPE_TOK))).status_code == 201
    r = await client.post("/v1/intelligence",
                          json=_intel("agent-over", model_id="llm-x", supersedes_id="base"),
                          headers=H(RESEARCH_TOK))
    assert r.status_code == 422
    assert "may only supersede its own records" in r.text
    # the agent principal is refused before supersession is even considered
    r = await client.post("/v1/intelligence",
                          json=_intel("agent-over-2", model_id="llm-x", supersedes_id="base"),
                          headers=H(WRITE_TOK))
    assert r.status_code == 422
    # the pipeline can supersede its own record; an admin can supersede anything
    r = await client.post("/v1/intelligence", json=_intel("base-2", supersedes_id="base"), headers=H(PIPE_TOK))
    assert r.status_code == 201
    r = await client.post("/v1/intelligence",
                          json=_intel("op-fix", model_id="operator-correction", supersedes_id="base-2"),
                          headers=H(ADMIN_TOK))
    assert r.status_code == 201
