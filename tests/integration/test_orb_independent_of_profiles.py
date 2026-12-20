"""ALT-ORB-01 keeps working with NO persona_profiles table at all.

The persona profiles are an addition: alt-backend's worker, the experiment runner / promoter
and ORB's agent jobs must behave as before the profiles existed. ORB's identity and skills are
code (contracts.profile), so a missing / failed seed or a broken table cannot stop the
opening-range gate, ORB's agent runs, or the lever and gate reports alt-backend reads.
"""

from __future__ import annotations

from alt_agi.agent_tier import service
from alt_agi.config import settings
from alt_agi.contracts.profile import ORB_PROFILE, ORB_STRATEGY_ID
from alt_agi.services.profiles import get_profile, is_orb_gate, list_profiles, require_skill
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    READ_TOK,
    H,
    _gateway_up,
    auth_on,
    client,
    db,
    mcp_session,
)
from tests.integration.test_levers_api import PATH as LEVERS, _seed


def _drop_profiles(db) -> None:
    db._db.execute("DROP TABLE IF EXISTS persona_profiles")


async def test_orb_profile_and_gate_come_from_code(db):
    _drop_profiles(db)
    assert await is_orb_gate(db, ORB_STRATEGY_ID) is True
    assert await is_orb_gate(db, "ALT-SWING-01") is False and await is_orb_gate(db, None) is False
    assert await get_profile(ORB_STRATEGY_ID) == ORB_PROFILE
    for skill in ORB_PROFILE.skill_ids:   # every ORB skill is admitted without a table
        await require_skill(ORB_STRATEGY_ID, skill)


async def test_lever_and_gate_reports_work_without_the_table(db, client):
    await _seed(db)
    _drop_profiles(db)
    body = (await client.get(LEVERS, headers=H(READ_TOK))).json()
    assert {x["lever_id"] for x in body["levers"]} >= {"regime_sizing", "doubtful_sizing"}
    gate = await client.get("/v1/analytics/intelligence-gate", headers=H(READ_TOK))
    assert gate.status_code == 200 and "not that profile" not in gate.text


async def test_orb_harness_run_starts_without_the_table(db, client):
    _drop_profiles(db)
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool(
            "begin_run", {"skill": "session-debrief", "session_date": "2026-12-15", "label": "orb-guard"}
        )
        assert not res.is_error, res.content
        assert res.structured_content["strategy_id"] == ORB_STRATEGY_ID
        await sess.call_tool("end_run", {})
    assert service.state().active is None


async def test_orb_on_demand_run_starts_without_the_table(db, client, monkeypatch):
    _drop_profiles(db)
    monkeypatch.setattr(settings, "AGENT_URL", "http://hermes.test:8642")
    r = await client.post("/v1/agent/runs", json={"skill": "pipeline-audit", "args": {}}, headers=H(ADMIN_TOK))
    assert r.status_code == 202, r.text


async def test_alt_orb_01_is_listed_without_the_table(db):
    _drop_profiles(db)
    db._db.execute("CREATE TABLE persona_profiles (strategy_id VARCHAR, template VARCHAR, document JSON, "
                   "recorded_at TIMESTAMPTZ, updated_at TIMESTAMPTZ)")  # empty: no custom profiles
    assert [p.strategy_id for p in await list_profiles()] == [ORB_STRATEGY_ID]
