"""Persons and their pots: an admin maps principals and strategies to a person; profiles name their
owner; the person (by authenticated principal, never agent text) sees their own pots."""

from __future__ import annotations

import json

import pytest

from alt_agi.config import settings
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    READ_TOK,
    TOKENS,
    H,
    _gateway_up,
    auth_on,
    client,
    db,
    mcp_session,
)

UI_TOK = "alt-ui-token-0123456789abcdef"
ME = {"person_id": "raghu", "display_name": "Raghu", "principals": ["hermes"], "strategies": ["ALT-ORB-01"]}


@pytest.fixture(autouse=True)
def ui_principal(monkeypatch, auth_on):  # noqa: F811
    tokens = [*json.loads(TOKENS), {"name": "alt-ui", "token": UI_TOK, "scopes": ["write"], "environments": ["paper"]}]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "COPILOT_PRINCIPALS", "alt-ui")


async def test_admin_maps_a_person_and_its_rules_hold(client, db):  # noqa: F811
    assert (await client.put("/v1/persons/raghu", json=ME, headers=H(UI_TOK))).status_code == 403
    assert (
        await client.put("/v1/persons/raghu", json={**ME, "strategies": ["NOPE"]}, headers=H(ADMIN_TOK))
    ).status_code == 422
    assert (await client.put("/v1/persons/other", json=ME, headers=H(ADMIN_TOK))).status_code == 422  # path mismatch
    r = await client.put("/v1/persons/raghu", json=ME, headers=H(ADMIN_TOK))
    assert r.status_code == 200 and r.json()["created"] is True
    clash = {**ME, "person_id": "someone", "principals": ["hermes"]}
    assert (await client.put("/v1/persons/someone", json=clash, headers=H(ADMIN_TOK))).status_code == 409


async def test_pots_combine_autonomous_strategies_and_owned_profiles(client, db):  # noqa: F811
    await client.put("/v1/persons/raghu", json=ME, headers=H(ADMIN_TOK))
    body = {"template": "asset_allocator", "owner": "raghu", "label": "Retirement (IRA)",
            "rules": [{"kind": "target_allocation", "targets": {"VTI": "60", "BND": "40"}}]}  # fmt: skip
    assert (
        await client.put("/v1/profiles/RAGHU-IRA", json={**body, "owner": "ghost"}, headers=H(UI_TOK))
    ).status_code == 422
    assert (await client.put("/v1/profiles/RAGHU-IRA", json=body, headers=H(UI_TOK))).status_code == 200
    mine = (await client.get("/v1/persons/me", headers=H(HERMES_TOK))).json()
    assert mine["person"]["person_id"] == "raghu"
    assert mine["pots"] == [
        {"kind": "autonomous", "strategy_id": "ALT-ORB-01", "label": "Opening-range breakout (ALT-ORB-01)",
         "stage": "paper", "executed_by": "alt-backend"},
        {"kind": "advisory", "strategy_id": "RAGHU-IRA", "label": "Retirement (IRA)", "template": "asset_allocator",
         "environment": "paper"},
    ]  # fmt: skip
    assert (await client.get("/v1/persons/me", headers=H(READ_TOK))).status_code == 404  # not mapped
    assert (await client.get("/v1/persons/raghu", headers=H(READ_TOK))).status_code == 403  # not their record
    assert (await client.get("/v1/persons/raghu", headers=H(ADMIN_TOK))).status_code == 200


async def test_the_agent_learns_whose_pots_from_the_principal(client, db):  # noqa: F811
    await client.put("/v1/persons/raghu", json=ME, headers=H(ADMIN_TOK))
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("get_my_pots", {})
        assert not res.is_error, res.content
        assert res.structured_content["person"]["person_id"] == "raghu"
        assert [p["strategy_id"] for p in res.structured_content["pots"]] == ["ALT-ORB-01"]
