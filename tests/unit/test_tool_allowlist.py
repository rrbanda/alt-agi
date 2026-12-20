"""Each skill may call only the tools its procedure uses. The catalogue stays one server."""

from __future__ import annotations

from alt_agi.agent_tier.catalog import AGENT_SKILLS
from alt_agi.agent_tier.tool_allowlist import SKILL_TOOLS, tool_allowed
from alt_agi.mcp_server.server import TOOL_NAMES


def test_profile_host_skills_do_not_take_the_opening_range_gate():
    blocked = {
        "get_lever_registry",
        "get_intelligence_gate_value",
        "create_experiment",
        "publish_session_debrief",
        "publish_execution_analysis",
    }
    for skill in (
        "profile-note",
        "profile-copilot",
        "session-plan",
        "session-review",
        "idea-review",
        "book-review",
        "exit-review",
        "event-brief",
        "short-thesis",
        "cover-review",
        "futures-session-brief",
        "futures-session-review",
        "structure-review",
        "cycle-review",
        "thesis-review",
        "holdings-review",
        "income-review",
        "rebalance-note",
        "allocation-review",
        "plan-check",
        "household-review",
    ):
        assert not blocked & SKILL_TOOLS[skill]
        assert "publish_advisory_analysis" in SKILL_TOOLS[skill]


def test_every_skill_has_a_closed_tool_set():
    assert set(SKILL_TOOLS) == set(AGENT_SKILLS)
    for skill, tools in SKILL_TOOLS.items():
        assert tools <= set(TOOL_NAMES), skill
        assert {"begin_run", "end_run"} <= tools


def test_opening_range_gate_tools_stay_off_skills_that_do_not_judge_them():
    gate = {"get_lever_registry", "get_intelligence_gate_value", "get_ops_status"}
    for skill in ("session-debrief", "regime-review", "catalyst-review", "premarket-check"):
        if skill == "premarket-check":
            assert "get_ops_status" in SKILL_TOOLS[skill]
            assert not gate - {"get_ops_status"} & SKILL_TOOLS[skill]
            continue
        assert not gate & SKILL_TOOLS[skill]


def test_experiment_writes_stay_on_the_research_skills():
    writers = {"create_experiment", "publish_experiment_result"}
    assert writers <= SKILL_TOOLS["quantitative-research"]
    assert "create_experiment" in SKILL_TOOLS["strategy-optimization"]
    assert "create_experiment" in SKILL_TOOLS["strategy-copilot"]
    assert "create_experiment" in SKILL_TOOLS["chat-action"]
    for skill in (
        "session-debrief",
        "performance-evaluation",
        "execution-analysis",
        "operator-copilot",
        "premarket-check",
        "pipeline-audit",
        "regime-review",
        "catalyst-review",
        "weekly-review",
        "alert-investigation",
    ):
        assert not writers & SKILL_TOOLS[skill]
    assert "publish_session_debrief" in SKILL_TOOLS["session-debrief"]
    assert "publish_session_debrief" not in SKILL_TOOLS["operator-copilot"]


def test_unknown_skill_and_foreign_tool_are_refused():
    assert tool_allowed("session-debrief", "get_snapshot") is True
    assert tool_allowed("session-debrief", "create_experiment") is False
    assert tool_allowed("not-a-skill", "get_snapshot") is False
