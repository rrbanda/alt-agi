"""Per-token environment access (ALT_AGI_API_TOKENS[].environments) — finding 9.

A principal restricted to ["paper"] cannot request environment=live, cannot fetch a
LIVE_ACTUAL record/snapshot by id, and cannot write live records. Principals without
a list stay unrestricted (backward compatible)."""
from __future__ import annotations

import json

import pytest

from alt_agi.api.auth import TokenConfigError, _parse_tokens
from alt_agi.config import settings
from tests.integration.test_data_integrity import _intel, _snap
from tests.integration.test_security_ops import H, client  # noqa: F401

PIPE_TOK = "pipeline-token-0123456789abcdef"
UI_TOK = "alt-ui-token-0123456789abcdef"
OPS_TOK = "ops-read-token-0123456789abcdef"
WRITER_TOK = "paper-writer-0123456789abcdef"
TOKENS = json.dumps([
    {"name": "pipeline", "token": PIPE_TOK, "scopes": ["write"]},
    {"name": "alt-ui", "token": UI_TOK, "scopes": ["read"], "environments": ["paper"]},
    {"name": "ops", "token": OPS_TOK, "scopes": ["read"]},
    {"name": "paper-writer", "token": WRITER_TOK, "scopes": ["write"], "environments": ["paper"]},
])


@pytest.fixture(autouse=True)
def tokens(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "API_TOKENS", TOKENS)
    monkeypatch.setattr(settings, "API_TOKEN", "")
    monkeypatch.setattr(settings, "DETERMINISTIC_PRODUCERS", "pipeline")


async def _seed(client):  # noqa: F811
    for body in (_intel("live-1", "LIVE_ACTUAL", "live"), _intel("paper-1"),
                 _intel("pub-1", "PUBLIC_OBSERVATION", "public")):
        r = await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))
        assert r.status_code == 201, r.text
    for body in (_snap("snap-live", "LIVE_ACTUAL", "live"), _snap("snap-paper")):
        r = await client.post("/v1/snapshots", json=body, headers=H(PIPE_TOK))
        assert r.status_code == 201, r.text


@pytest.mark.asyncio
async def test_restricted_principal_cannot_query_other_environment(client):  # noqa: F811
    await _seed(client)
    for path in ("/v1/intelligence", "/v1/intelligence/history", "/v1/snapshots",
                 "/v1/session/today"):
        r = await client.get(path, params={"environment": "live", "strategy_id": "ALT-ORB-01"},
                             headers=H(UI_TOK))
        assert r.status_code == 403, (path, r.text)
        assert r.json()["detail"]["error"] == "ENVIRONMENT_FORBIDDEN"
    r = await client.get("/v1/intelligence/export", params={"environment": "live", "strategy_id": "ALT-ORB-01"},
                         headers=H(UI_TOK))
    assert r.status_code == 403
    # its own environment works; omitted → PUBLIC only
    r = await client.get("/v1/intelligence", params={"environment": "paper"}, headers=H(UI_TOK))
    assert sorted(i["intelligence_id"] for i in r.json()["items"]) == ["paper-1", "pub-1"]
    r = await client.get("/v1/intelligence", headers=H(UI_TOK))
    assert [i["intelligence_id"] for i in r.json()["items"]] == ["pub-1"]
    # research rows across all environments need an explicit environment
    r = await client.get("/v1/intelligence", params={"exclude_fixtures": "false"}, headers=H(UI_TOK))
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_session_default_environment_is_enforced(client, monkeypatch):  # noqa: F811
    tokens = json.loads(TOKENS) + [{"name": "live-ui", "token": "live-ui-token-0123456789abc",
                                    "scopes": ["read"], "environments": ["live"]}]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    r = await client.get("/v1/session/today", params={"strategy_id": "ALT-ORB-01"},
                         headers=H("live-ui-token-0123456789abc"))
    assert r.status_code == 403   # environment defaults to paper


@pytest.mark.asyncio
async def test_by_id_reads_enforce_record_environment(client):  # noqa: F811
    await _seed(client)
    assert (await client.get("/v1/intelligence/live-1", headers=H(UI_TOK))).status_code == 403
    assert (await client.get("/v1/snapshots/snap-live", headers=H(UI_TOK))).status_code == 403
    assert (await client.get("/v1/intelligence/paper-1", headers=H(UI_TOK))).status_code == 200
    assert (await client.get("/v1/intelligence/pub-1", headers=H(UI_TOK))).status_code == 200
    assert (await client.get("/v1/snapshots/snap-paper", headers=H(UI_TOK))).status_code == 200
    # unrestricted principal (no list) — backward compatible
    r = await client.get("/v1/intelligence/live-1", headers=H(OPS_TOK))
    assert r.status_code == 200 and r.json()["context"]["source_type"] == "LIVE_ACTUAL"
    assert (await client.get("/v1/snapshots/snap-live", headers=H(OPS_TOK))).status_code == 200


@pytest.mark.asyncio
async def test_restricted_writer_cannot_write_other_environment(client):  # noqa: F811
    r = await client.post("/v1/snapshots", json=_snap("w-live", "LIVE_ACTUAL", "live"), headers=H(WRITER_TOK))
    assert r.status_code == 403
    r = await client.post("/v1/snapshots", json=_snap("w-paper"), headers=H(WRITER_TOK))
    assert r.status_code == 201, r.text
    body = _intel("w-live-intel", "LIVE_ACTUAL", "live", model_id="llm-x", skill_name="session-debrief",
                  typed_output_type="AdvisoryAnalysis",
                  typed_output={"advisory_only": True, "analysis_kind": "SESSION_DEBRIEF"})
    assert (await client.post("/v1/intelligence", json=body, headers=H(WRITER_TOK))).status_code == 403


@pytest.mark.parametrize("envs", [[], "paper", [""], [1]])
def test_environments_must_be_non_empty_list_of_names(envs):
    raw = json.dumps([{"name": "x", "token": "0123456789abcdefg", "scopes": ["read"], "environments": envs}])
    with pytest.raises(TokenConfigError, match="environments"):
        _parse_tokens(raw, "")
