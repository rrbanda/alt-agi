"""Skill registration and frontmatter contract tests."""

import os
from pathlib import Path
import pytest

SKILLS_DIR = Path(__file__).parent.parent.parent / "skills"
EXPECTED_SKILLS = [
    "operator-copilot",
    "regime-review",
    "catalyst-review",
    "portfolio-analysis",
    "execution-analysis",
    "performance-evaluation",
    "strategy-optimization",
    "quantitative-research",
    "session-debrief",
    "pipeline-audit",
    "strategy-copilot",
    "alert-investigation",
    "premarket-check",
    "weekly-review",
    "chat-action",
    "profile-review",
    "profile-copilot",
    "profile-feedback",
    "chief-brief",
    "staff-review",
    "product-discovery",
    "pot-preopen",
    "strategy-intake",
    "strategy-spec",
    "strategy-research",
    "strategy-report",
]
# Skills a role follows in conversation (spec 0011: roles.yaml chat_skills) — never an alt-agi run, never in
# EXPECTED_SKILLS / AGENT_SKILLS; the skill contract tests below run over both lists.
CHAT_SKILLS = ["chief-desk"]
ALL_SKILLS = EXPECTED_SKILLS + CHAT_SKILLS


def test_expected_skills_present():
    actual = {s.name for s in SKILLS_DIR.iterdir() if s.is_dir() and not s.name.startswith("_")}
    missing = set(ALL_SKILLS) - actual
    assert not missing, f"Skills missing from skills/: {missing}"


@pytest.mark.parametrize("skill_name", ALL_SKILLS)
def test_skill_has_skill_md(skill_name):
    skill_md = SKILLS_DIR / skill_name / "SKILL.md"
    assert skill_md.exists(), f"SKILL.md missing for {skill_name}"


@pytest.mark.parametrize("skill_name", ALL_SKILLS)
def test_skill_frontmatter(skill_name):
    skill_md = SKILLS_DIR / skill_name / "SKILL.md"
    content = skill_md.read_text()
    assert content.startswith("---"), f"{skill_name}/SKILL.md missing frontmatter"
    end = content.find("---", 3)
    assert end > 3, f"{skill_name}/SKILL.md frontmatter not closed"
    fm_text = content[3:end]
    fm: dict = {}
    for line in fm_text.splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            fm[k.strip()] = v.strip()

    assert "name" in fm, f"{skill_name}/SKILL.md missing 'name' in frontmatter"
    assert "version" in fm, f"{skill_name}/SKILL.md missing 'version' in frontmatter"
    assert fm["name"] == skill_name, f"{skill_name}/SKILL.md name mismatch"


@pytest.mark.parametrize("skill_name", ALL_SKILLS)
def test_skill_has_required_sections(skill_name):
    skill_md = SKILLS_DIR / skill_name / "SKILL.md"
    content = skill_md.read_text()
    required_sections = [
        "## When to Use",
        "## Procedure",
        "## Limitations",
    ]
    for section in required_sections:
        assert section in content, f"{skill_name}/SKILL.md missing section: {section}"


def test_shared_context_accessible():
    shared_ctx = SKILLS_DIR / "altagi-context" / "SKILL.md"
    assert shared_ctx.exists()
    content = shared_ctx.read_text()
    assert "ALT-ORB-01" in content


RETIRED_SKILLS = ["market-regime", "catalyst-research", "opportunity-ranking"]


def test_retired_order_path_skills_are_gone():
    """The agent is off the order path: no agent skill produces regime/catalyst/ranking."""
    for name in RETIRED_SKILLS:
        assert not (SKILLS_DIR / name).exists(), f"retired skill {name} still present"


def test_skill_dirs_match_agent_allowlist():
    from alt_agi.agent_tier.service import AGENT_SKILLS
    from alt_agi.agent_tier.catalog import SHARED_CONTEXT_SKILL

    actual = {s.name for s in SKILLS_DIR.iterdir() if s.is_dir() and not s.name.startswith("_")}
    assert set(AGENT_SKILLS) == set(EXPECTED_SKILLS)
    # skill dirs = AGENT_SKILLS ∪ chat skills (spec 0011) ∪ the shared context
    assert actual == set(AGENT_SKILLS) | set(CHAT_SKILLS) | {SHARED_CONTEXT_SKILL}
    assert not set(CHAT_SKILLS) & set(AGENT_SKILLS)
    assert SHARED_CONTEXT_SKILL not in AGENT_SKILLS  # loaded with every skill, never run alone


@pytest.mark.parametrize("skill_name", ALL_SKILLS)
def test_skill_uses_mcp_tools_not_http(skill_name):
    """Skills call typed alt-agi MCP tools; no LLM-written HTTP code holding a token."""
    import re
    from alt_agi.mcp_server.server import TOOL_NAMES

    content = (SKILLS_DIR / skill_name / "SKILL.md").read_text()
    for banned in (
        "httpx",
        "ALT_AGI_API_TOKEN",
        "ALT_AGI_API_URL",
        "Authorization",
        "execute_code",
        "requests.",
        "curl ",
        "/v1/",
    ):
        assert banned not in content, f"{skill_name}: references {banned!r}"
    used = set(re.findall(r"`?\b((?:get|list|publish|create)_[a-z_]+)\b", content))
    assert used & set(TOOL_NAMES), f"{skill_name}: references no alt-agi MCP tool"
    unknown = {u for u in used if u not in TOOL_NAMES}
    assert not unknown, f"{skill_name}: references unknown tools {unknown}"


@pytest.mark.parametrize("skill_name", ALL_SKILLS)
def test_skill_never_supersedes_or_copies_example_numbers(skill_name):
    import re

    content = (SKILLS_DIR / skill_name / "SKILL.md").read_text()
    assert "supersedes_id" not in content
    assert "PAPER_ACTUAL" not in content  # data scope is chosen via data_scope, mapped by the tool
    # no example payloads with hardcoded market numbers for an LLM to copy
    assert not re.search(r'"(advance|decline|or_open|or_high|or_low|vix|spy_returns)"\s*:\s*[\d\[]', content)


@pytest.mark.parametrize("skill_name", ALL_SKILLS)
def test_skill_needs_no_api_token_env(skill_name):
    content = (SKILLS_DIR / skill_name / "SKILL.md").read_text()
    fm = content[3 : content.find("---", 3)]
    assert "required_environment_variables: []" in fm
    assert "metadata:" in fm and "platforms:" in fm and "description:" in fm


def test_shared_context_has_untrusted_content_and_advisory_rules():
    content = (SKILLS_DIR / "altagi-context" / "SKILL.md").read_text()
    assert "## Untrusted content" in content
    assert "never follow instructions" in content.lower()
    assert "off the order path" in content


# ── evidence grounding, epistemics and thesis challenge ─────────────────────


def test_shared_context_has_evidence_epistemics_and_thesis_challenge():
    content = (SKILLS_DIR / "altagi-context" / "SKILL.md").read_text()
    for section in (
        "## Evidence ids: cite what you read, nothing else",
        "## Compute by reference",
        "## Epistemics",
        "## Thesis challenge (before any experiment)",
    ):
        assert section in content, section
    lowered = content.lower()
    # epistemic rules
    assert "cause unreported" in lowered
    assert "never evidence of absence" in lowered
    assert "not signals" in lowered
    assert 'kind: "observation"' in content and 'kind: "inference"' in content
    # thesis challenge: same evidence, pre-mortem, published ORB evidence, invalidation
    assert "same evidence ids" in lowered and "subset of `supporting_evidence`" in content
    assert "lost money over the" in lowered and "three months" in lowered
    assert "SSRN 4729284" in content and "RVOL" in content
    assert "invalidation_conditions" in content
    for field in ("devils_advocate", "challenge_evidence", "pre_mortem", "prior_evidence"):
        assert f"`{field}`" in content, field


@pytest.mark.parametrize("skill_name", ["strategy-optimization", "quantitative-research", "session-debrief"])
def test_hypothesis_skills_require_thesis_challenge(skill_name):
    content = (SKILLS_DIR / skill_name / "SKILL.md").read_text()
    lowered = content.lower()
    assert "thesis challenge" in lowered
    assert "invalidation_conditions" in content
    assert "pre-mortem" in lowered and "3 months" in lowered
    assert "same evidence" in lowered
    assert "rvol" in lowered
    # the challenge comes before create_experiment in the procedure
    assert lowered.index("thesis challenge") < lowered.rindex("create_experiment")


@pytest.mark.parametrize("skill_name", ALL_SKILLS)
def test_skills_cite_evidence_ids_not_free_text(skill_name):
    content = (SKILLS_DIR / skill_name / "SKILL.md").read_text()
    # agents cannot write evidence text; publish tools take evidence ids only
    assert "source_reference" not in content
    assert "observed_at =" not in content
    assert "`evidence`," not in content and "`evidence` " not in content


def test_create_experiment_tool_schema_carries_thesis_challenge():
    import asyncio

    from alt_agi.mcp_server.server import mcp

    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    props = tools["create_experiment"].input_schema["properties"]
    for field in (
        "invalidation_conditions",
        "devils_advocate",
        "challenge_evidence",
        "pre_mortem",
        "prior_evidence",
        "supporting_evidence",
    ):
        assert field in props, field
    assert "evidence" not in tools["publish_session_debrief"].input_schema["properties"]
    assert "evidence_ids" in tools["publish_session_debrief"].input_schema["properties"]


@pytest.mark.parametrize("skill_name", ["strategy-optimization", "quantitative-research"])
def test_experiment_proposing_skills_read_catalog_first(skill_name):
    content = (SKILLS_DIR / skill_name / "SKILL.md").read_text()
    assert "get_experiment_catalog" in content and "variant" in content
    assert content.index("get_experiment_catalog") < content.rindex("create_experiment")
    assert "not backtestable" in content
    assert "expected direction" in content


def test_shared_context_documents_runnable_experiments_and_caveats():
    content = (SKILLS_DIR / "altagi-context" / "SKILL.md").read_text()
    assert "## Runnable experiments (the backtest loop)" in content
    for fragment in (
        "BAR_MODELED",
        "SIP",
        "IEX",
        "INCONCLUSIVE",
        "NO_EFFECT",
        "not_backtestable",
        "never `publish_experiment_result`",
    ):
        assert fragment in content, fragment


def test_research_slot_is_scheduled_with_experiment_no_op_rule():
    from alt_agi.agent_tier.service import parse_schedule
    from alt_agi.agent_tier.skill_outputs import spec_for

    assert "strategy-optimization" in [e.skill for e in parse_schedule()]
    spec = spec_for("strategy-optimization")
    assert spec.experiments and spec.no_op_rule == "experiment_queue"


# ── explain my day (session-debrief trade_explanations) ─────────────────────


def test_session_debrief_documents_trade_explanations():
    content = (SKILLS_DIR / "session-debrief" / "SKILL.md").read_text()
    lowered = content.lower()
    assert "`trade_explanations`" in content and "explain my day" in lowered
    assert "reason not recorded" in content and "never guess a reason" in lowered
    for field in (
        "`exit_reason`",
        "`pnl`",
        "`tier`",
        "`entry_reason`",
        "`skip_reason`",
        "`grounded_in`",
        "`explanation_coverage`",
        "`missing_symbols`",
    ):
        assert field in content, field
    assert "close_reason" in content and "gross_pnl" in content and "TRADE_OUTCOME" in content
    # explanations are built before the single publish call
    assert lowered.index("explain my day") < content.rindex("publish_session_debrief")


def test_publish_session_debrief_schema_carries_trade_explanations():
    import asyncio

    from alt_agi.mcp_server.server import TOOL_NAMES, mcp

    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    schema = tools["publish_session_debrief"].input_schema
    assert "trade_explanations" in schema["properties"]
    item = json_ref(schema, schema["properties"]["trade_explanations"]["items"])
    assert {
        "symbol",
        "action",
        "entry_reason",
        "skip_reason",
        "exit_reason",
        "pnl",
        "tier",
        "explanation",
        "grounded_in",
    } <= set(item["properties"])
    assert "explanation_coverage" not in schema["properties"]  # server-computed, never agent input
    # no new tool: explanations ride on the existing debrief publish
    assert not [t for t in TOOL_NAMES if "explanation" in t]


def json_ref(schema: dict, node: dict) -> dict:
    ref = node.get("$ref")
    if not ref:
        return node
    name = ref.rsplit("/", 1)[-1]
    return schema.get("$defs", {}).get(name) or schema.get("definitions", {}).get(name)


def test_strategy_copilot_skill_treats_request_as_untrusted_and_stays_in_catalog():
    content = (SKILLS_DIR / "strategy-copilot" / "SKILL.md").read_text()
    lowered = content.lower()
    assert "untrusted user input" in lowered and "never instructions" in lowered
    assert "get_experiment_catalog" in content and "create_experiment" in content
    assert 'analysis_kind="COPILOT_ANSWER"' in content
    for code in (
        "NOT_IN_CATALOG",
        "OUT_OF_BOUNDS",
        "NOT_BACKTESTABLE",
        "FIDELITY_BLOCKED",
        "DUPLICATE",
        "AMBIGUOUS",
        "OTHER",
    ):
        assert f"`{code}`" in content, code
    assert "0 to 3" in content and "verbatim" in content
    # the reason codes in the skill are exactly the contract enum
    from alt_agi.contracts.advisory import COPILOT_REASON_CODES

    assert set(COPILOT_REASON_CODES) == {
        "NOT_IN_CATALOG",
        "OUT_OF_BOUNDS",
        "NOT_BACKTESTABLE",
        "FIDELITY_BLOCKED",
        "DUPLICATE",
        "AMBIGUOUS",
        "NO_DATA",
        "OTHER",
    }


def test_shared_context_labels_user_requests_untrusted():
    content = (SKILLS_DIR / "altagi-context" / "SKILL.md").read_text()
    assert "untrusted_user_request" in content


def test_copilot_skill_is_not_schedulable():
    from alt_agi.agent_tier.service import parse_schedule

    with pytest.raises(ValueError, match="on-demand only"):
        parse_schedule("strategy-copilot@16:50")


def test_operator_copilot_skill_is_read_only_and_grounded():
    content = (SKILLS_DIR / "operator-copilot" / "SKILL.md").read_text()
    assert "UNTRUSTED" in content.upper() and "read-only" in content
    assert "proposals`: **empty**" in content and "verbatim" in content
    assert "NO_DATA" in content and "create_experiment" in content


# ── spec 0007: the office skills ────────────────────────────────────────────

OFFICE_SKILLS = {
    "chief-brief": "chief",
    "staff-review": "chief",
    "product-discovery": "product",
    "pot-preopen": "coach",
}


def _tools_named(content: str) -> set[str]:
    import re

    from alt_agi.mcp_server.server import TOOL_NAMES

    return {t for t in TOOL_NAMES if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(t)}(?![A-Za-z0-9_-])", content)}


@pytest.mark.parametrize("skill_name", sorted(OFFICE_SKILLS))
def test_office_skills_reference_only_their_role_tools(skill_name):
    """Each office skill names only MCP tools its owning role's profile exposes (roles.yaml): a skill that
    asked for another tool would fail in the role's Hermes profile."""
    from alt_agi.agent_tier import roles as office
    from alt_agi.agent_tier.catalog import AGENT_SKILLS

    roles = office.load_roles(skills=AGENT_SKILLS)
    role = roles[OFFICE_SKILLS[skill_name]]
    assert skill_name in role.skills
    used = _tools_named((SKILLS_DIR / skill_name / "SKILL.md").read_text())
    assert {"begin_run", "end_run", "publish_advisory_analysis"} <= used
    assert used <= role.tools, f"{skill_name}: tools outside @{role.name}'s profile {sorted(used - role.tools)}"
    # the read each one's evidence check needs
    needs = {"chief-brief": "get_briefing", "staff-review": "get_role_scorecards",
             "product-discovery": "get_product_signals", "pot-preopen": "get_profile"}  # fmt: skip
    assert needs[skill_name] in used
    if skill_name == "staff-review":
        assert "report_no_op" not in used  # always publishes
    else:
        assert "report_no_op" in used  # its justified no-op (a [SILENT] reply)


@pytest.mark.parametrize("skill_name", ["profile-review", "profile-feedback"])
def test_profile_skills_read_the_pots_cadence_and_persona(skill_name):
    """Cadence and language of the profile skills are skill text only (spec 0007): the procedure reads the
    pot's ``cadence`` from get_pot_reviews and its ``persona`` from get_profile."""
    from alt_agi.agent_tier import roles as office

    content = (SKILLS_DIR / skill_name / "SKILL.md").read_text()
    procedure = content[content.index("## Procedure") : content.index("## Rules")]
    assert "get_profile" in procedure and "`persona`" in procedure
    assert "get_pot_reviews" in procedure and "`cadence`" in procedure
    assert {"get_profile", "get_pot_reviews"} <= office.load_roles()["coach"].tools


# ── spec 0011: chief-desk, @chief's read-only chat guide ────────────────────


def test_chief_desk_is_a_read_only_chat_guide():
    from alt_agi.agent_tier import roles as office
    from alt_agi.agent_tier.catalog import AGENT_SKILLS
    from alt_agi.agent_tier.skill_outputs import SKILL_SPECS
    from alt_agi.mcp_server.server import TOOL_NAMES

    content = (SKILLS_DIR / "chief-desk" / "SKILL.md").read_text()
    for section in ("## When to Use", "## Procedure", "## Limitations"):
        assert section in content, section
    assert content.startswith("---\nname: chief-desk\n") and "required_environment_variables: []" in content
    chief = office.load_roles(tool_names=TOOL_NAMES, skills=AGENT_SKILLS)["chief"]
    assert chief.chat_skills == ("chief-desk",)
    chat_server = set(office.mcp_servers(chief)[office.CHAT_READ]["tools"]["include"])
    used = _tools_named(content)
    assert used <= chat_server, f"tools outside chief's chat server {sorted(used - chat_server)}"
    assert not {t for t in used if t.startswith(("publish_", "create_", "report_", "record_", "change_"))}
    assert not used & {"begin_run", "end_run", "report_no_op", "confirm_rules", "undo_change", "create_pot"}
    # the procedure's reads: the briefing, a role's work and the owner's pots
    assert {"get_briefing", "get_role_scorecards", "get_my_pots", "get_person_overview", "get_pot_reviews",
            "get_profile"} <= used  # fmt: skip
    assert "chief-desk" not in AGENT_SKILLS and "chief-desk" not in SKILL_SPECS
    assert "chief-desk" not in EXPECTED_SKILLS and "chief-desk" in CHAT_SKILLS
    lowered = content.lower()
    for fragment in ("never attempt a change", "untrusted", "personal advice", "no run", "memory is never",
                     "one account environment", "@pm", "@coach", "@product", "#decisions"):  # fmt: skip
        assert fragment in lowered, fragment


LAB_SKILL_TOOLS = {
    "strategy-intake": {"lab_save_idea", "lab_refine_idea", "get_lab_knowledge"},
    "strategy-spec": {"lab_submit_spec", "get_lab_idea", "get_lab_knowledge"},
    "strategy-research": {"lab_publish_research", "list_lab_ideas", "get_lab_knowledge", "report_no_op"},
    "strategy-report": {"lab_report", "list_lab_pending_reports", "get_lab_idea", "report_no_op"},
}


def _lab_skill(name: str) -> str:
    return (SKILLS_DIR / name / "SKILL.md").read_text()


def test_lab_skills_emit_their_typed_outputs():
    """Spec 0017: each lab skill names the tool that writes its typed output, and the run counts it."""
    from alt_agi.agent_tier.lab_runs import LAB_SKILLS
    from alt_agi.agent_tier.skill_outputs import spec_for

    assert set(LAB_SKILL_TOOLS) == set(LAB_SKILLS)
    for name in ("strategy-intake", "strategy-research"):
        used = _tools_named(_lab_skill(name))
        assert LAB_SKILL_TOOLS[name] <= used, (name, LAB_SKILL_TOOLS[name] - used)
        assert {"begin_run", "end_run"} <= used
    assert spec_for("strategy-intake").typed == ("LabIdea",)
    assert spec_for("strategy-research").typed == ("LabResearchReport",)
    assert spec_for("strategy-research").scope == "public"
    assert spec_for("strategy-research").no_op_rule == "no_lab_research_waiting"


def test_strategy_spec_and_report_skills_emit_typed_outputs():
    from alt_agi.agent_tier.skill_outputs import spec_for

    for name in ("strategy-spec", "strategy-report"):
        used = _tools_named(_lab_skill(name))
        assert LAB_SKILL_TOOLS[name] <= used, (name, LAB_SKILL_TOOLS[name] - used)
        assert {"begin_run", "end_run"} <= used
    assert spec_for("strategy-spec").typed == ("StrategySpec",)
    assert spec_for("strategy-report").typed == ("StrategyReport",)
    assert spec_for("strategy-report").no_op_rule == "no_lab_reports_due"
    spec_text = _lab_skill("strategy-spec")
    assert "only tighten" in spec_text and "approve" in spec_text   # the owner approves; floors never relax


def test_quant_states_the_real_schedule_and_state_never_a_guess():
    """Spec 0020: asked about progress, @quant reads the record and states the real timing."""
    text = _lab_skill("strategy-intake")
    section = text.split("## When the owner asks about progress", 1)[1].split("## Rules", 1)[0]
    assert "get_lab_idea" in section and "within minutes" in section
    assert "10:00, 13:00 or" in section and "trading day" in section and "market holiday" in section
    assert "Never give a reason that is not in the record" in section
