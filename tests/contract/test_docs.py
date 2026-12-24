"""Spec 0021: the surface freeze is written where every coding agent reads first."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_agents_md_states_the_surface_freeze():
    agents = (ROOT / "AGENTS.md").read_text()
    section = agents.split("### Surface freeze (spec 0021", 1)[1].split("\n## ", 1)[0]
    assert "20 trading sessions" in section and "real use" in section
    for surface in ("endpoint", "MCP tool", "skill", "role"):
        assert surface in section
    assert "fixes, measurement" in section
    assert "Surface freeze (spec 0021)" in (ROOT / "specs" / "README.md").read_text()
