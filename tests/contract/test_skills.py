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
        "## When to Use",
        "## Available Tools",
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


def test_skill_references_actual_tools():
    """Skills must reference MCP tools or analytics module paths that are actually implemented."""
    # MCP tool prefixes registered in mcp_adapter.py
    mcp_tools = {
        "mcp_alt_agi_",
        "get_snapshot",
        "list_snapshots",
        "list_intelligence",
        "get_intelligence",
        "publish_intelligence",
        "calculate_market_analytics",
        "calculate_ranking",
        "calculate_portfolio_metrics",
        "calculate_execution_metrics",
        "calculate_performance_metrics",
        "get_sec_filings",
        "get_financial_news",
        "create_experiment",
        "get_experiment",
        "submit_experiment_results",
    }
    for skill_name in EXPECTED_SKILLS:
        skill_md = SKILLS_DIR / skill_name / "SKILL.md"
        content = skill_md.read_text()
        has_tool = any(tool in content for tool in mcp_tools)
        assert has_tool, (
            f"{skill_name}/SKILL.md does not reference any implemented MCP tools. "
            f"Tools must be callable via the alt-agi MCP adapter."
        )
