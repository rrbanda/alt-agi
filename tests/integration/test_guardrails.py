"""The product's guardrails in one place: what alt-agi refuses for persons, end to end.

Pot writes (ownership, chat runs, stale cards, thresholds) are pinned in test_pot_changes.py and
the decision check in test_decision_check.py; this file pins the advice boundary on agent text and
the neutrality of what the agent is given to say."""

from __future__ import annotations

import pathlib

from alt_agi.agent_tier.harness_runs import BeginRequest, begin_harness_run
from alt_agi.contracts.approach_menu import NOTICE, QUESTIONS, approaches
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

_SUITABILITY = ("suits you", "right for you", "fits you", "best for you", "we recommend", "you should")


async def test_a_review_that_gives_advice_is_refused_and_the_persons_words_may_be_quoted(client, db):  # noqa: F811
    await _setup_swing(client)
    await check_strategy(SID, ON, providers=_providers())
    await begin_harness_run("hermes", BeginRequest("profile-review", ON_S, strategy_id=SID))
    async with mcp_session(HERMES_TOK) as sess:
        ev = (await sess.call_tool("get_profile", {"session_date": ON_S})).structured_content["evidence_id"]
        idea = await sess.call_tool("list_snapshots", {"strategy_id": SID, "snapshot_type": "PROFILE_IDEA",
                                                       "environment": "paper", "include_payload": True})  # fmt: skip
        idea_ev = idea.structured_content["evidence_id"]
        advice = await sess.call_tool("publish_advisory_analysis", {
            "analysis_kind": "PROFILE_REVIEW", "summary": "MSFT broke its level. You should sell MSFT.",
            "observations": [{"statement": "MSFT closed below the invalidation level.", "grounded_in": [ev]}],
            "evidence_ids": [ev]})  # fmt: skip
        assert advice.is_error and "personal advice" in advice.content[0].text
        quoted = await sess.call_tool("publish_advisory_analysis", {
            "analysis_kind": "PROFILE_REVIEW",
            "summary": 'MSFT closed below the level of your idea, "Trend continuation after the pullback."',
            "observations": [{"statement": "MSFT closed below the invalidation level.", "grounded_in": [ev, idea_ev]}],
            "evidence_ids": [ev, idea_ev]})  # fmt: skip
        assert not quoted.is_error, quoted.content
        assert (await sess.call_tool("end_run", {})).structured_content["verified"] is True


def test_what_the_agent_is_given_to_say_is_neutral():
    assert "never" in NOTICE and "suits you" in NOTICE  # the notice states the boundary itself
    texts = [q.question for q in QUESTIONS]
    for a in approaches():
        texts += [a.what_it_is, a.time_needed, a.what_can_go_wrong, *(b.statement for b in a.base_rates)]
    blob = " ".join(texts).lower()
    assert not [w for w in _SUITABILITY if w in blob]
    for skill in ("chat-action", "profile-review", "profile-copilot"):
        text = pathlib.Path(f"skills/{skill}/SKILL.md").read_text().lower()
        assert "never" in text and not [w for w in ("suits you", "we recommend") if w in text], skill
