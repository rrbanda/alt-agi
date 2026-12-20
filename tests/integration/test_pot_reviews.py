"""The quiet daily review's data gate: pots whose stored check is not clean and not yet reviewed are
`due`; Hermes' cron job begins a profile-review run per due pot (begin_run subject = the pot)."""

from __future__ import annotations

from alt_agi.services.profile_checks import check_strategy
from tests.integration.test_agent_tier import H, client, db, mcp_session  # noqa: F401 — fixtures
from tests.integration.test_profiles import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    ON,
    ON_S,
    SID,
    UI_TOK,
    _providers,
    _setup_swing,
    auth_on,
    ui_principal,
)


async def test_a_dirty_check_is_due_until_its_review_is_verified(client, db):  # noqa: F811
    await _setup_swing(client)
    empty = (await client.get("/v1/profiles/reviews", params={"session_date": ON_S}, headers=H(ADMIN_TOK))).json()
    assert empty["due"] == [] and empty["pots"][0]["days"][0]["check_id"] is None
    await check_strategy(SID, ON, providers=_providers())
    gate = (await client.get("/v1/profiles/reviews", params={"session_date": ON_S}, headers=H(ADMIN_TOK))).json()
    assert gate["due"] == [SID] and gate["heartbeat_due"] is True  # 2026-12-18 is the week's last session
    day = gate["pots"][0]["days"][0]
    assert day["clean"] is False and day["breach"] >= 1 and day["reviewed"] is None
    async with mcp_session(HERMES_TOK) as sess:
        due = (await sess.call_tool("get_pot_reviews", {"session_date": ON_S})).structured_content
        assert due["due"] == [SID]
        begun = await sess.call_tool("begin_run", {"skill": "profile-review", "session_date": ON_S, "subject": SID,
                                                   "label": "altagi-pot-reviews"})  # fmt: skip
        assert not begun.is_error, begun.content
        assert begun.structured_content["strategy_id"] == SID
        ev = (await sess.call_tool("get_profile", {"session_date": ON_S})).structured_content["evidence_id"]
        pub = await sess.call_tool("publish_advisory_analysis", {
            "analysis_kind": "PROFILE_REVIEW", "summary": "MSFT closed below the idea's invalidation level.",
            "observations": [{"statement": "MSFT closed below the invalidation level.", "grounded_in": [ev]}],
            "evidence_ids": [ev]})  # fmt: skip
        assert not pub.is_error, pub.content
        assert (await sess.call_tool("end_run", {})).structured_content["verified"] is True
        again = await sess.call_tool("begin_run", {"skill": "profile-review", "session_date": ON_S, "subject": SID})
        assert again.is_error and "duplicate" in again.content[0].text
    after = (await client.get("/v1/profiles/reviews", params={"session_date": ON_S}, headers=H(ADMIN_TOK))).json()
    assert after["due"] == [] and after["pots"][0]["days"][0]["reviewed"] == "published"
    week = (await client.get("/v1/profiles/reviews", params={"session_date": ON_S, "window_days": 5},
                             headers=H(UI_TOK))).json()  # fmt: skip
    assert len(week["pots"][0]["days"]) == 5 and week["totals"]["reviews"] == 1 and week["totals"]["missing"] == 4
