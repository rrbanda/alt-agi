"""Skill registration and frontmatter contract tests."""
import os
from pathlib import Path
import pytest

SKILLS_DIR = Path(__file__).parent.parent.parent / "skills"
EXPECTED_SKILLS = [
    "market-regime",
    "catalyst-research",
    "opportunity-ranking",
    "portfolio-analysis",
    "execution-analysis",
    "performance-evaluation",
    "strategy-optimization",
    "quantitative-research",
]


def test_exactly_eight_skills():
    actual = [s.name for s in SKILLS_DIR.iterdir() if s.is_dir() and not s.name.startswith("_")]
    assert sorted(actual) == sorted(EXPECTED_SKILLS), f"Skills mismatch: {actual}"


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
        "## Purpose",
        "## Available tools",
        "## Deterministic analytical procedure",
        "## Structured output contract",
        "## Limitations",
    ]
    for section in required_sections:
        assert section in content, f"{skill_name}/SKILL.md missing section: {section}"


def test_shared_context_accessible():
    shared_ctx = SKILLS_DIR / "_shared" / "context.md"
    assert shared_ctx.exists()
    content = shared_ctx.read_text()
    assert "ALT-ORB-01" in content


def test_skill_references_actual_tools():
    """Skills must reference tools in the analytics module."""
    analytics_tools = {
        "analytics.market",
        "analytics.technical",
        "analytics.ranking",
        "analytics.portfolio",
        "analytics.execution",
        "analytics.performance",
        "analytics.research",
    }
    for skill_name in EXPECTED_SKILLS:
        skill_md = SKILLS_DIR / skill_name / "SKILL.md"
        content = skill_md.read_text()
        # Every skill should reference at least one real tool
        has_tool = any(tool in content for tool in analytics_tools) or \
                   "API: POST /v1/analytics" in content
        assert has_tool, f"{skill_name}/SKILL.md does not reference any real tools"
