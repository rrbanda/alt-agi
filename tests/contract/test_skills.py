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


def test_skill_references_rest_api():
    """Skills must reference the alt-agi REST API or execute_code/httpx pattern."""
    # Skills call the REST API via execute_code — no MCP adapter needed
    rest_patterns = {
        "/v1/analytics/",
        "/v1/intelligence",
        "/v1/snapshots",
        "/v1/experiments",
        "httpx",
        "execute_code",
        "ALT_AGI_API_URL",
        "REST API",
    }
    for skill_name in EXPECTED_SKILLS:
        skill_md = SKILLS_DIR / skill_name / "SKILL.md"
        content = skill_md.read_text()
        has_ref = any(pattern in content for pattern in rest_patterns)
        assert has_ref, (
            f"{skill_name}/SKILL.md does not reference the alt-agi REST API or execute_code pattern."
        )
