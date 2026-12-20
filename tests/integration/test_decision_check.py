"""Check before a decision: the pot's own rules on the book as it would be after the considered
trade, against fetched facts (recorded provider answers here). Read-only, owner only."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

import pytest

from alt_agi.config import settings
from alt_agi.market_calendar import session_date_et
from alt_agi.services import profile_facts
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    READ_TOK,
    TOKENS,
    H,
    auth_on,
    client,
    db,
    mcp_session,
)

UI_TOK = "alt-ui-token-0123456789abcdef"
OTHER_TOK = "other-ui-token-0123456789abcdef"
POT = "RAGHU-SWING"
TODAY = date.fromisoformat(session_date_et())
EARNINGS = TODAY + timedelta(days=10)
_REAL_PROVIDERS = profile_facts.FactProviders
CLOSES = {"MSFT": 400.0, "NVDA": 200.0}


def _fake_providers() -> Any:
    async def closes(symbols: list[str], days: int, on: date) -> dict[str, Any]:
        return {"symbols": {s: {"available": True, "dates": [on.isoformat()], "closes": [CLOSES[s]]} for s in symbols}}

    async def filings(symbol: str) -> dict[str, Any]:
        return {"available": True, "filings": []}

    return _REAL_PROVIDERS(
        closes=closes,
        filings=filings,
        earnings=lambda s: {"available": True, "dates": [EARNINGS.isoformat()] if s == "NVDA" else []},
        dividends=lambda s: {"available": True, "dividends": []},
        halts=lambda: {"available": True, "halts": []},
        macro=lambda: [{"available": True, "events": []}],
    )


@pytest.fixture(autouse=True)
def persons_on(monkeypatch, auth_on):  # noqa: F811
    tokens = [
        *json.loads(TOKENS),
        {"name": "alt-ui", "token": UI_TOK, "scopes": ["write"], "environments": ["paper"]},
        {"name": "other-ui", "token": OTHER_TOK, "scopes": ["write"], "environments": ["paper"]},
    ]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "COPILOT_PRINCIPALS", "alt-ui,other-ui")
    monkeypatch.setattr(profile_facts, "FactProviders", lambda: _fake_providers())


async def _setup(client) -> None:  # noqa: F811
    me = {"person_id": "raghu", "display_name": "Raghu", "principals": ["alt-ui"], "strategies": []}
    assert (await client.put("/v1/persons/raghu", json=me, headers=H(ADMIN_TOK))).status_code == 200
    other = {"person_id": "sam", "display_name": "Sam", "principals": ["other-ui"], "strategies": []}
    assert (await client.put("/v1/persons/sam", json=other, headers=H(ADMIN_TOK))).status_code == 200
    rules = [{"kind": "max_weight", "max_pct": "30"}]
    body = {"template": "swing_trader", "owner": "raghu", "label": "Swing account", "rules": rules}
    assert (await client.put(f"/v1/profiles/{POT}", json=body, headers=H(UI_TOK))).status_code == 200
    book = {"strategy_id": POT, "cash": {"old": "0", "new": "10000"},
            "positions": [{"symbol": "MSFT", "new": {"quantity": "10", "side": "long"}}]}  # fmt: skip
    assert (await client.post("/v1/persons/me/changes/holdings", json=book, headers=H(UI_TOK))).status_code == 200


def _q(**kw: Any) -> dict[str, Any]:
    return {"strategy_id": POT, "symbol": "NVDA", "side": "buy", **kw}


async def test_the_trade_as_it_would_be_against_the_persons_rules(client, db):  # noqa: F811
    await _setup(client)
    hold = (EARNINGS + timedelta(days=5)).isoformat()
    r = await client.get("/v1/persons/me/decision-check", params=_q(quantity=30, hold_until=hold), headers=H(UI_TOK))
    assert r.status_code == 200, r.text
    check = r.json()
    assert check["price"] == "200.00" and check["pot_label"] == "Swing account" and check["reason_missing"] is True
    by_rule = {c["rule"]: c for c in check["changes"]}
    assert by_rule["max_weight"]["before"] == "ok" and by_rule["max_weight"]["after"] == "breach"
    assert "NVDA 42.86%" in by_rule["max_weight"]["summary"]  # 6000 / 14000
    assert (
        "NVDA" in by_rule["idea:NVDA:earnings_in_hold"]["summary"]
        and by_rule["idea:NVDA:earnings_in_hold"]["before"] is None
    )
    assert "not a recommendation" in check["notice"]


async def test_without_a_quantity_concentration_is_named_as_unchecked(client, db):  # noqa: F811
    await _setup(client)
    params = _q(reason="Breakout above the 50-day after the dip; my rule: only buy trends")
    check = (await client.get("/v1/persons/me/decision-check", params=params, headers=H(UI_TOK))).json()
    assert check["needs_quantity"] is True and check["reason_missing"] is False
    assert "max_weight" not in {c["rule"] for c in check["changes"]}


async def test_only_the_owner_checks_a_pot(client, db):  # noqa: F811
    await _setup(client)
    assert (await client.get("/v1/persons/me/decision-check", params=_q(), headers=H(OTHER_TOK))).status_code == 403
    assert (await client.get("/v1/persons/me/decision-check", params=_q(), headers=H(READ_TOK))).status_code == 403
    orb = {**_q(), "strategy_id": "ALT-ORB-01"}
    assert (await client.get("/v1/persons/me/decision-check", params=orb, headers=H(UI_TOK))).status_code == 403


async def test_before_de_risking_the_person_sees_their_own_plan(client, db):  # noqa: F811
    await _setup(client)
    plan = {"drawdown_plan": "Hold through a fall; sell only if the thesis breaks.", "drawdown_trigger_pct": "15"}
    change = {"strategy_id": POT, "plan": {"new": plan}}
    assert (await client.post("/v1/persons/me/changes/profile", json=change, headers=H(UI_TOK))).status_code == 200
    sell = await client.get("/v1/persons/me/decision-check", params={**_q(), "symbol": "MSFT", "side": "sell",
                                                                     "quantity": 10}, headers=H(UI_TOK))  # fmt: skip
    assert sell.json()["your_plan"]["drawdown_plan"] == plan["drawdown_plan"]
    buy = await client.get("/v1/persons/me/decision-check", params=_q(), headers=H(UI_TOK))
    assert buy.json()["your_plan"] is None
