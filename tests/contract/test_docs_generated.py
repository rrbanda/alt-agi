"""AGENTS.md reference sections are generated from the code (refactoring plan S14).

Fails when an endpoint, setting, role, migration, MCP tool, agent skill / schedule or
alert rule changed without regenerating AGENTS.md:

    uv run python scripts/gen_docs.py
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _gen_docs():
    spec = importlib.util.spec_from_file_location("gen_docs", ROOT / "scripts" / "gen_docs.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_agents_md_generated_sections_are_current():
    gen = _gen_docs()
    current = (ROOT / "AGENTS.md").read_text()
    assert gen.render(current) == current, "AGENTS.md is stale — run: uv run python scripts/gen_docs.py"


def test_every_generator_has_a_marker_and_sections_are_non_empty():
    gen = _gen_docs()
    text = (ROOT / "AGENTS.md").read_text()
    names = set(re.findall(r"<!-- BEGIN GENERATED: ([a-z-]+) -->", text))
    assert names == set(gen.GENERATORS)
    for name, fn in gen.GENERATORS.items():
        assert fn().count("\n| ") >= 2, name  # a header and at least one row


def test_docs_carry_no_hand_maintained_test_counts():
    """Test counts go stale on every PR: neither README nor AGENTS.md states one."""
    for doc in ("README.md", "AGENTS.md"):
        assert not re.search(r"#\s*\d+\s+passed", (ROOT / doc).read_text()), doc


def test_every_setting_is_documented_in_the_configuration_reference():
    from alt_agi.config import Settings

    text = (ROOT / "docs" / "reference" / "configuration.md").read_text()
    missing = [f"ALT_AGI_{name}" for name in Settings.model_fields if f"`ALT_AGI_{name}`" not in text]
    assert not missing, f"document in docs/reference/configuration.md: {missing}"
