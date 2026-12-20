"""GET /v1/analytics/intelligence-gate + MCP get_intelligence_gate_value."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from alt_agi.api.snapshots import snapshot_row
from alt_agi.storage.duckdb_repositories import IntelligenceRepo, SnapshotRepo
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    HERMES_TOK, READ_TOK, H, _gateway_up, auth_on, client, db, mcp_session,
)
from alt_agi.config import settings

PATH = "/v1/analytics/intelligence-gate"
SD = "2030-01-02"
PAPER_ONLY_TOK = "paper-only-read-0123456789abcdef"
LIVE_ONLY_TOK = "live-only-read-0123456789abcdefg"


def _ctx(env: str, st: str) -> dict:
    return {"installation_id": "alt-backend", "environment": env, "account_ref": "ACCT",
            "strategy_id": "ALT-ORB-01", "strategy_version": "1.0.0", "config_digest": "d",
            "session_id": f"sess-{env}", "session_date": SD, "data_feed": "iex", "source_type": st}


async def _snap(db, snap_id: str, stype: str, payload: dict, env: str = "paper", st: str = "PAPER_ACTUAL"):
    body = {"snapshot_id": snap_id, "snapshot_type": stype, "context": _ctx(env, st),
            "observed_at": "2030-01-02T21:10:00Z", "available_at": "2030-01-02T21:10:00Z",
            "quality": "COMPLETE", "payload": payload, "source_ref": "test"}
    assert await SnapshotRepo(db).insert(snapshot_row(body)) == "created"


async def _ranking(db, env: str = "paper", st: str = "PAPER_ACTUAL"):
    now = datetime.now(timezone.utc)
    row = {"intelligence_id": f"opportunity-ranking-{SD}-{env}", "skill_name": "opportunity-ranking",
           "model_id": "deterministic", **_ctx(env, st), "as_of": now, "valid_until": now + timedelta(hours=6),
           "status": "COMPLETE", "typed_output_type": "CandidateRanking",
           "typed_output": {"rankings": [{"symbol": "AAA", "contextual_rank": 1, "tier": "approved"},
                                         {"symbol": "DDD", "contextual_rank": 2, "tier": "doubtful"}]}}
    assert await IntelligenceRepo(db).insert(row) == "created"


async def _seed(db):
    await _snap(db, "to-paper", "TRADE_OUTCOME", {"session_date": SD, "closed_trades": [
        {"symbol": "AAA", "gross_pnl": 30.0, "quantity": 10}, {"symbol": "DDD", "gross_pnl": -80.0, "quantity": 40}]})
    await _snap(db, "dec-paper", "DECISION", {"decisions": [
        {"symbol": "AAA", "reason_code": "approved", "baseline_quantity": 10, "shadow_quantity": None,
         "actual_quantity": 10, "consumption_result": "GATE_APPROVED"},
        {"symbol": "DDD", "reason_code": "doubtful", "baseline_quantity": 40, "shadow_quantity": 20,
         "actual_quantity": 40, "consumption_result": "GATE_DOUBTFUL"}]})
    await _snap(db, "to-live", "TRADE_OUTCOME", {"session_date": SD, "closed_trades": [
        {"symbol": "LLL", "gross_pnl": 999.0, "quantity": 1}]}, env="live", st="LIVE_ACTUAL")
    await _ranking(db)


async def test_paper_default_report(db, client):
    await _seed(db)
    r = await client.get(PATH, headers=H(READ_TOK))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["environment"] == "paper" and body["verdict"]["verdict"] == "COLLECTING"
    assert {t["symbol"] for t in body["trades"]} == {"AAA", "DDD"}          # live trade never visible
    ddd = next(t for t in body["trades"] if t["symbol"] == "DDD")
    assert ddd["tier_source"] == "decision" and ddd["counterfactual_source"] == "recorded"
    assert (ddd["qty_with_gate"], ddd["qty_without_gate"], ddd["gate_effect"]) == (20, 40, 40.0)
    assert body["gate_effect"]["total_gate_effect"] == 40.0
    assert set(body["by_environment"]) == {"paper"}
    assert body["caveats"] and "identical fills" in body["caveats"][0]


async def test_environment_isolation(db, client):
    await _seed(db)
    live = (await client.get(PATH, params={"environment": "live"}, headers=H(READ_TOK))).json()
    assert [t["symbol"] for t in live["trades"]] == ["LLL"]
    assert live["trades"][0]["tier"] == "unknown"     # paper ranking / decisions never label live trades
    pub = (await client.get(PATH, params={"environment": "public"}, headers=H(READ_TOK))).json()
    assert pub["trades"] == [] and pub["verdict"]["verdict"] == "COLLECTING"
    bad = await client.get(PATH, params={"environment": "staging"}, headers=H(READ_TOK))
    assert bad.status_code == 422


async def test_auth_and_environment_restricted_tokens(db, client, monkeypatch):
    await _seed(db)
    assert (await client.get(PATH)).status_code == 401
    assert (await client.get(PATH, headers=H("not-a-valid-token-xxxxxxxx"))).status_code == 401
    tokens = json.loads(settings.API_TOKENS.get_secret_value()) + [
        {"name": "paper-ui", "token": PAPER_ONLY_TOK, "scopes": ["read"], "environments": ["paper"]},
        {"name": "live-ui", "token": LIVE_ONLY_TOK, "scopes": ["read"], "environments": ["live"]}]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    assert (await client.get(PATH, headers=H(PAPER_ONLY_TOK))).status_code == 200
    r = await client.get(PATH, params={"environment": "live"}, headers=H(PAPER_ONLY_TOK))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "ENVIRONMENT_FORBIDDEN"
    # the default environment (paper) is enforced too
    r = await client.get(PATH, headers=H(LIVE_ONLY_TOK))
    assert r.status_code == 403
    assert (await client.get(PATH, params={"environment": "live"}, headers=H(LIVE_ONLY_TOK))).status_code == 200


async def test_query_validation_and_thresholds(db, client):
    await _seed(db)
    r = await client.get(PATH, params={"start": "2030-01-03", "end": "2030-01-02"}, headers=H(READ_TOK))
    assert r.status_code == 422
    r = await client.get(PATH, params={"start": "2030-01-03"}, headers=H(READ_TOK))
    assert r.json()["trades"] == []
    r = await client.get(PATH, params={"min_sessions": 1, "min_gated_trades": 2, "min_doubtful_trades": 1,
                                       "min_nonzero_sessions": 1}, headers=H(READ_TOK))
    body = r.json()
    assert body["config"]["min_sessions"] == 1
    # one session, 2 gated trades: thresholds met; a single session cannot give a CI → no detectable effect
    assert body["verdict"]["verdict"] == "NO_DETECTABLE_EFFECT"


async def test_mcp_tool_registered_and_read_only(db):
    await _seed(db)
    async with mcp_session(HERMES_TOK) as sess:
        tools = {t.name: t for t in (await sess.list_tools()).tools}
        assert "get_intelligence_gate_value" in tools
        props = tools["get_intelligence_gate_value"].input_schema["properties"]
        assert set(props["environment"]["enum"]) == {"paper", "live"}
        res = await sess.call_tool("get_intelligence_gate_value", {})
        assert not res.is_error, res.content
        out = json.loads(res.content[0].text)
        assert out["verdict"]["verdict"] == "COLLECTING"
        assert out["trades"] == [] and out["trades_omitted"] == 2
    # nothing was written
    assert db._db.execute("SELECT count(*) FROM intelligence").fetchone()[0] == 1
