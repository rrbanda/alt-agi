"""GET /v1/analytics/levers + MCP get_lever_registry (synthetic data only)."""
from __future__ import annotations

import json

from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    HERMES_TOK, READ_TOK, H, _gateway_up, auth_on, client, db, mcp_session,
)
from tests.integration.test_intel_gate_api import SD, _snap

PATH = "/v1/analytics/levers"


def _e(lid, before, after, mode="active", source="alt-agi"):
    return {"lever_id": lid, "source": source, "mode": mode, "applied": before != after,
            "qty_before": before, "qty_after": after, "factor": None, "detail": None}


CHAIN = [_e("doubtful_sizing", 50, 50), _e("market_regime_rule", 50, 50, source="rule"),
         _e("regime_sizing", 50, 37), _e("predicted_return_scaling", 37, 37),
         _e("model_haircut", 37, 37), _e("risk_budget_cap", 37, 37, source="rule")]


async def _seed(db):
    await _snap(db, "to-paper", "TRADE_OUTCOME", {"session_date": SD, "closed_trades": [
        {"symbol": "AAAA", "gross_pnl": -74.0, "quantity": 37}]})
    await _snap(db, "dec-paper", "DECISION", {"decisions": [
        {"symbol": "AAAA", "reason_code": "approved", "baseline_quantity": 50, "actual_quantity": 37,
         "lever_effects": CHAIN}]})
    await _snap(db, "to-live", "TRADE_OUTCOME", {"session_date": SD, "closed_trades": [
        {"symbol": "LLLL", "gross_pnl": 9.0, "quantity": 1}]}, env="live", st="LIVE_ACTUAL")


async def test_registry_reports_per_lever_effect(db, client):
    await _seed(db)
    r = await client.get(PATH, headers=H(READ_TOK))
    assert r.status_code == 200, r.text
    body = r.json()
    reg = next(x for x in body["levers"] if x["lever_id"] == "regime_sizing")
    assert reg["observed_mode"] == "active" and reg["total_effect"] == 26.0
    assert reg["value"]["verdict"] == "COLLECTING"
    assert {t["symbol"] for t in body["trades"]} == {"AAAA"}          # live never visible
    assert body["data_availability"]["complete_sessions"] == 1


async def test_filter_isolation_validation_and_auth(db, client):
    await _seed(db)
    one = (await client.get(PATH, params={"lever_id": "regime_sizing"}, headers=H(READ_TOK))).json()
    assert [x["lever_id"] for x in one["levers"]] == ["regime_sizing"]
    assert {t["lever_id"] for t in one["trades"]} == {"regime_sizing"}
    pub = (await client.get(PATH, params={"environment": "public"}, headers=H(READ_TOK))).json()
    assert pub["trades"] == []
    assert (await client.get(PATH, params={"environment": "x"}, headers=H(READ_TOK))).status_code == 422
    bad = await client.get(PATH, params={"start": "2030-01-03", "end": "2030-01-02"}, headers=H(READ_TOK))
    assert bad.status_code == 422
    assert (await client.get(PATH)).status_code == 401


async def test_mcp_tool(db):
    await _seed(db)
    async with mcp_session(HERMES_TOK) as sess:
        tools = {t.name: t for t in (await sess.list_tools()).tools}
        assert "get_lever_registry" in tools
        res = await sess.call_tool("get_lever_registry", {})
        assert not res.is_error, res.content
        out = json.loads(res.content[0].text)
        assert out["trades"] == [] and out["trades_omitted"] == 6
        assert any(x["lever_id"] == "eligibility_exclusion" for x in out["levers"])
