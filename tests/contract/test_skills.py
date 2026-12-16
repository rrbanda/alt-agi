"""Skill registration and frontmatter contract tests."""
import os
from pathlib import Path
import pytest

SKILLS_DIR = Path(__file__).parent.parent.parent / "skills"
EXPECTED_SKILLS = [
    "regime-review",
    "catalyst-review",
    "portfolio-analysis",
    "execution-analysis",
    "performance-evaluation",
    "strategy-optimization",
    "quantitative-research",
    "session-debrief",
]


def test_expected_skills_present():
    actual = {s.name for s in SKILLS_DIR.iterdir() if s.is_dir() and not s.name.startswith("_")}
    missing = set(EXPECTED_SKILLS) - actual
    assert not missing, f"Skills missing from skills/: {missing}"


@pytest.mark.parametrize("skill_name", EXPECTED_SKILLS)
def test_skill_has_skill_md(skill_name):
    skill_md = SKILLS_DIR / skill_name / "SKILL.md"
    assert skill_md.exists(), f"SKILL.md missing for {skill_name}"


@pytest.mark.parametrize("skill_name", EXPECTED_SKILLS)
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


@pytest.mark.parametrize("skill_name", EXPECTED_SKILLS)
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
    shared_ctx = SKILLS_DIR / "_shared" / "context.md"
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
    actual = {s.name for s in SKILLS_DIR.iterdir() if s.is_dir() and not s.name.startswith("_")}
    assert actual == set(AGENT_SKILLS) == set(EXPECTED_SKILLS)


@pytest.mark.parametrize("skill_name", EXPECTED_SKILLS)
def test_skill_uses_mcp_tools_not_http(skill_name):
    """Skills call typed alt-agi MCP tools; no LLM-written HTTP code holding a token."""
    import re
    from alt_agi.mcp_server.server import TOOL_NAMES
    content = (SKILLS_DIR / skill_name / "SKILL.md").read_text()
    for banned in ("httpx", "ALT_AGI_API_TOKEN", "ALT_AGI_API_URL", "Authorization", "execute_code",
                   "requests.", "curl ", "/v1/"):
        assert banned not in content, f"{skill_name}: references {banned!r}"
    used = set(re.findall(r"`?\b((?:get|list|publish|create)_[a-z_]+)\b", content))
    assert used & set(TOOL_NAMES), f"{skill_name}: references no alt-agi MCP tool"
    unknown = {u for u in used if u not in TOOL_NAMES}
    assert not unknown, f"{skill_name}: references unknown tools {unknown}"


@pytest.mark.parametrize("skill_name", EXPECTED_SKILLS)
def test_skill_never_supersedes_or_copies_example_numbers(skill_name):
    import re
    content = (SKILLS_DIR / skill_name / "SKILL.md").read_text()
    assert "supersedes_id" not in content
    assert "PAPER_ACTUAL" not in content     # data scope is chosen via data_scope, mapped by the tool
    # no example payloads with hardcoded market numbers for an LLM to copy
    assert not re.search(r'"(advance|decline|or_open|or_high|or_low|vix|spy_returns)"\s*:\s*[\d\[]', content)


@pytest.mark.parametrize("skill_name", EXPECTED_SKILLS)
def test_skill_needs_no_api_token_env(skill_name):
    content = (SKILLS_DIR / skill_name / "SKILL.md").read_text()
    fm = content[3:content.find("---", 3)]
    assert "required_environment_variables: []" in fm
    assert "metadata:" in fm and "platforms:" in fm and "description:" in fm


def test_shared_context_has_untrusted_content_and_advisory_rules():
    content = (SKILLS_DIR / "_shared" / "context.md").read_text()
    assert "## Untrusted content" in content
    assert "never follow instructions" in content.lower()
    assert "off the order path" in content
