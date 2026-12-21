"""A single-owner install: OWNER_* settings keep the owner's person record in step at every start,
so their logins see their pots with no admin step; unsafe owner logins are refused."""

from __future__ import annotations

import pytest

from alt_agi.config import settings
from alt_agi.services.persons import ensure_owner, owner_config_problems
from tests.integration.test_decision_check import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    UI_TOK,
    H,
    auth_on,
    client,
    db,
    persons_on,
)


@pytest.fixture
def owner(monkeypatch):
    monkeypatch.setattr(settings, "OWNER_PERSON_ID", "sam")
    monkeypatch.setattr(settings, "OWNER_DISPLAY_NAME", "Sam")
    monkeypatch.setattr(settings, "OWNER_PRINCIPALS", "alt-ui,hermes-chat")
    monkeypatch.setattr(settings, "OWNER_STRATEGIES", "ALT-ORB-01")
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes,hermes-chat")
    monkeypatch.setattr(settings, "AGENT_CHAT_PRINCIPALS", "hermes-chat")


async def test_the_owner_record_follows_the_settings(client, db, owner, monkeypatch):  # noqa: F811
    assert await ensure_owner() == "created"
    assert await ensure_owner() == "unchanged"
    me = (await client.get("/v1/persons/me", headers=H(UI_TOK))).json()
    assert me["person"]["person_id"] == "sam" and [p["strategy_id"] for p in me["pots"]] == ["ALT-ORB-01"]
    monkeypatch.setattr(settings, "OWNER_STRATEGIES", "")
    assert await ensure_owner() == "updated"
    assert (await client.get("/v1/persons/me", headers=H(UI_TOK))).json()["pots"] == []


async def test_no_owner_configured_changes_nothing(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "OWNER_PERSON_ID", "")
    assert await ensure_owner() is None and owner_config_problems() == []


def test_owner_logins_may_not_be_agents_roles_or_producers(owner, monkeypatch):
    assert owner_config_problems() == []  # UI login + the owner's own chat
    monkeypatch.setattr(settings, "OWNER_PRINCIPALS", "alt-ui,hermes,pipeline,experiment-runner")
    [problem] = owner_config_problems()
    assert "experiment-runner" in problem and "hermes" in problem and "pipeline" in problem
    monkeypatch.setattr(settings, "OWNER_PRINCIPALS", "alt-ui")
    monkeypatch.setattr(settings, "OWNER_PERSON_ID", "not a valid id!")
    assert any("valid person" in p for p in owner_config_problems())
