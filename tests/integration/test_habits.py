"""Targeted feedback over a pot's stored book (owner only, read-only)."""

from __future__ import annotations

from datetime import date

from alt_agi.market_calendar import previous_trading_day, session_date_et
from tests.integration.test_agent_tier import client, db, mcp_session  # noqa: F401 — fixtures
from tests.integration.test_decision_check import (  # noqa: F401 — fixtures
    OTHER_TOK,
    POT,
    UI_TOK,
    H,
    _setup,
    auth_on,
    persons_on,
)

D1 = previous_trading_day(previous_trading_day(previous_trading_day(date.fromisoformat(session_date_et()))))
D2 = previous_trading_day(date.fromisoformat(session_date_et()))


async def test_habits_from_the_pots_own_fills(client, db):  # noqa: F811
    await _setup(client)
    fills = [
        {"fill_id": "b1", "symbol": "NVDA", "side": "buy", "quantity": "10", "price": "200", "filled_at": f"{D1}T15:00:00Z"},
        {"fill_id": "s1", "symbol": "NVDA", "side": "sell", "quantity": "10", "price": "190", "filled_at": f"{D2}T15:00:00Z"},
    ]  # fmt: skip
    r = await client.post("/v1/persons/me/changes/holdings", json={"strategy_id": POT, "fills_added": fills},
                          headers=H(UI_TOK))  # fmt: skip
    assert r.status_code == 200, r.text
    report = (await client.get("/v1/persons/me/habits", params={"strategy_id": POT}, headers=H(UI_TOK))).json()
    assert report["holding"]["trips"] == 1 and report["holding"]["realized_pnl"] == "-100.00"
    assert report["turnover"]["fills"] == 2 and report["trips"][0]["symbol"] == "NVDA"
    assert [a["rule"] for a in report["adherence"]] == ["max_weight"]
    disp = report["disposition"]  # NVDA sold at a loss while MSFT (bought nowhere in the book) is not in it
    assert disp["realized_losses"] == 1 and disp["realized_gains"] == 0 and disp["plr"] == "1.00"
    assert any("fees" in n for n in report["not_measured"]) and "not what to do" in report["notice"]
    assert (
        await client.get("/v1/persons/me/habits", params={"strategy_id": POT}, headers=H(OTHER_TOK))
    ).status_code == 403
