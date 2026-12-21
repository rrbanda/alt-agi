"""/triage, /spec and /review-vs-spec are written once and installed for every coding tool."""

from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_loader = importlib.machinery.SourceFileLoader(
    "install_agent_commands", str(ROOT / "scripts" / "install-agent-commands")
)
_spec = importlib.util.spec_from_loader("install_agent_commands", _loader)
cmds = importlib.util.module_from_spec(_spec)
_loader.exec_module(cmds)


def test_installed_commands_match_their_source():
    expected = cmds.expected()
    assert {p.parent.name if p.name == "SKILL.md" else p.stem for p in expected} == {"triage", "spec", "review-vs-spec"}
    stale = [str(p.relative_to(ROOT)) for p, text in expected.items() if not p.is_file() or p.read_text() != text]
    assert not stale, f"run scripts/install-agent-commands: {stale}"
