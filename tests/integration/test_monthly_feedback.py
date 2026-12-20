"""Monthly targeted feedback per pot (profile-feedback runs begun by the daily cron job on the month's
first session) and all of a person's pots together (combined holdings, stated vs revealed risk)."""

from __future__ import annotations

from tests.integration.test_agent_tier import H, client, db, mcp_session  # noqa: F401 — fixtures
from tests.integration.test_decision_check import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    POT,
    TODAY,
    UI_TOK,
    _setup,
    auth_on,
    persons_on,
)
from tests.integration.test_habits import D1, D2

HERMES_TOK = "hermes-token-0123456789abcdef"
DAY = D2.isoformat()


async def _trip(client) -> None:  # noqa: F811
    fills = [
        {"fill_id": "b1", "symbol": "NVDA", "side": "buy", "quantity": "10", "price": "200", "filled_at": f"{D1}T15:00:00Z"},
        {"fill_id": "s1", "symbol": "NVDA", "side": "sell", "quantity": "10", "price": "190", "filled_at": f"{D2}T15:00:00Z"},
    ]  # fmt: skip
    r = await client.post("/v1/persons/me/changes/holdings", json={"strategy_id": POT, "fills_added": fills},
                          headers=H(UI_TOK))  # fmt: skip
    assert r.status_code == 200, r.text


async def test_a_quiet_month_is_a_justified_no_op_and_an_active_one_is_published(client, db):  # noqa: F811
    await _setup(client)
    async with mcp_session(HERMES_TOK) as sess:
        outside = await sess.call_tool("get_habits", {"strategy_id": POT})
        assert outside.is_error  # the cron principal acts for no person: only inside a run for the pot
        begun = await sess.call_tool("begin_run", {"skill": "profile-feedback", "session_date": DAY, "subject": POT,
                                                   "label": "altagi-pot-feedback"})  # fmt: skip
        assert not begun.is_error, begun.content
        habits = (await sess.call_tool("get_habits", {"strategy_id": POT})).structured_content
        assert habits["holding"]["trips"] == 0
        noop = await sess.call_tool("report_no_op", {"reason": "no activity", "evidence_ids": [habits["evidence_id"]]})
        assert not noop.is_error, noop.content
        end = (await sess.call_tool("end_run", {})).structured_content
        assert end["verified"] is True and end["outcome"] == "no_op", end
    await _trip(client)
    async with mcp_session(HERMES_TOK) as sess:
        prev = await sess.call_tool("begin_run", {"skill": "profile-feedback", "session_date": D1.isoformat(),
                                                  "subject": POT})  # fmt: skip
        assert not prev.is_error, prev.content
        habits = (await sess.call_tool("get_habits", {"strategy_id": POT})).structured_content
        ev = habits["evidence_id"]
        noop = await sess.call_tool("report_no_op", {"reason": "nothing", "evidence_ids": [ev]})
        assert noop.is_error  # a month with a trip is not a no-op
        pub = await sess.call_tool("publish_advisory_analysis", {
            "analysis_kind": "PROFILE_FEEDBACK",
            "summary": "One closed trip this window: NVDA lost 100.00.",
            "observations": [{"statement": "The NVDA trip lost 100.00.", "grounded_in": [ev]}],
            "open_questions": ["One trip is few trips — does this match how the month felt?"],
            "evidence_ids": [ev]})  # fmt: skip
        assert not pub.is_error, pub.content
        assert (await sess.call_tool("end_run", {})).structured_content["verified"] is True


async def test_all_pots_together_show_a_name_held_in_several(client, db):  # noqa: F811
    await _setup(client)
    body = {"template": "fundamental_investor", "label": "Long term",
            "rules": [{"kind": "max_weight", "max_pct": "50"}]}  # fmt: skip
    r = await client.post("/v1/persons/me/changes/pot", json=body, headers=H(UI_TOK))
    assert r.status_code == 200, r.text
    other = r.json()["strategy_id"]
    book = {"strategy_id": other, "cash": {"old": "0", "new": "1000"},
            "positions": [{"symbol": "MSFT", "new": {"quantity": "5", "side": "long"}}]}  # fmt: skip
    assert (await client.post("/v1/persons/me/changes/holdings", json=book, headers=H(UI_TOK))).status_code == 200
    view = (await client.get("/v1/persons/me/overview", headers=H(UI_TOK))).json()
    assert view["in_several_pots"] == ["MSFT"] and view["total_value"] == "17000.00"  # 14000 + 3000
    msft = view["combined"][0]
    assert msft["symbol"] == "MSFT" and msft["value"] == "6000.00" and msft["weight_of_all_pots_pct"] == "35.29"
    assert {p["strategy_id"] for p in view["pots"]} == {POT, other}
    assert (await client.get("/v1/persons/me/overview", headers=H(ADMIN_TOK))).status_code == 404  # not a person
    gate = (await client.get("/v1/profiles/reviews", params={"session_date": TODAY.isoformat()},
                             headers=H(ADMIN_TOK))).json()  # fmt: skip
    assert "feedback_due" in gate
