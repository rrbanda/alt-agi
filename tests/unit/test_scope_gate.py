"""The scope gate (spec 0000): no feature code without an approved spec, and no change outside it."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("scope_gate", ROOT / "scripts" / "scope_gate.py")
gate = importlib.util.module_from_spec(_spec)
sys.modules["scope_gate"] = gate
_spec.loader.exec_module(gate)  # type: ignore[union-attr]

CONFIG = json.loads((ROOT / "specs" / "gate.json").read_text())
SPEC = gate.Spec(
    "specs/0042-x.md",
    {"id": "0042", "status": "approved", "areas": ["alt_agi/services/thing.py", "alt_agi/api/thing.py"],
     "contracts": ["api"], "done_when": []},
)  # fmt: skip


def _c(*files: str, lines: int = 10) -> gate.Change:
    return gate.Change(list(files), {f: lines for f in files})


def test_feature_files_outside_declared_areas_are_blocked():
    ok = gate.evaluate("spec/0042-x", _c("alt_agi/services/thing.py", "tests/unit/test_thing.py", "docs/a.md"), SPEC,
                       None, CONFIG)  # fmt: skip
    assert ok == []
    [problem] = gate.evaluate("spec/0042-x", _c("alt_agi/services/thing.py", "alt_agi/main.py"), SPEC, None, CONFIG)
    assert "outside spec 0042's areas: alt_agi/main.py" in problem


def test_undeclared_contract_change_is_blocked():
    declared = gate.evaluate("spec/0042-x", _c("alt_agi/api/thing.py", "tests/golden/data/openapi.json"), SPEC, None,
                             CONFIG)  # fmt: skip
    assert declared == []
    problems = gate.evaluate("spec/0042-x", _c("alt_agi/services/thing.py", "tests/golden/data/mcp_tools.json"), SPEC,
                             None, CONFIG)  # fmt: skip
    assert any("contract change not declared in spec 0042: mcp" in p for p in problems)


def test_unapproved_or_edited_spec_blocks_the_build():
    draft = gate.Spec(SPEC.path, {**SPEC.meta, "status": "draft"})
    assert any(
        "not approved" in p for p in gate.evaluate("spec/0042-x", _c("alt_agi/api/thing.py"), draft, None, CONFIG)
    )
    edited = gate.evaluate("spec/0042-x", _c("alt_agi/api/thing.py"), SPEC, "the spec has uncommitted edits", CONFIG)
    assert any("approval does not hold" in p for p in edited)
    assert gate.evaluate("spec/0042-x", _c("alt_agi/api/thing.py"), None, None, CONFIG)[0].startswith("no spec file")
    boot = gate.Spec("specs/0042-x.md", {"id": "0042", "approval": "bootstrap"})
    assert gate.approval_problem(boot) == "only spec 0000 may use the bootstrap approval"


def test_fix_and_chore_tiers_have_caps_and_no_contract_changes():
    assert (
        gate.evaluate("fix/123-null-close", _c("alt_agi/services/x.py", "tests/unit/test_x.py"), None, None, CONFIG)
        == []
    )
    no_test = gate.evaluate("fix/123-null-close", _c("alt_agi/services/x.py"), None, None, CONFIG)
    assert any("regression test" in p for p in no_test)
    big = gate.evaluate("chore/tidy", _c("alt_agi/services/x.py", lines=400), None, None, CONFIG)
    assert any("at most 300 lines" in p for p in big)
    contract = gate.evaluate("chore/tidy", _c("alt_agi/storage/migrations/m0099_x.py"), None, None, CONFIG)
    assert any("may not change contracts (schema)" in p for p in contract)


def test_code_on_an_unnamed_branch_is_blocked():
    [problem] = gate.evaluate("my-idea", _c("alt_agi/services/x.py", "docs/a.md"), None, None, CONFIG)
    assert "code changed on branch 'my-idea'" in problem
    assert (
        gate.evaluate("my-idea", _c("docs/a.md", "specs/0042-x.md"), None, None, CONFIG) == []
    )  # docs / specs are fine
    assert gate.tier_for("spec/0042-x") == ("feature", "0042") and gate.tier_for("fix/12-y") == ("fix", "12")


def test_tool_check_blocks_an_edit_outside_the_spec():
    assert gate.tool_check("spec/0042-x", "alt_agi/services/thing.py", SPEC, CONFIG) is None
    assert "outside spec 0042" in gate.tool_check("spec/0042-x", "alt_agi/main.py", SPEC, CONFIG)
    assert "editing code on main" in gate.tool_check("main", "alt_agi/main.py", None, CONFIG)
    assert gate.tool_check("main", "docs/a.md", None, CONFIG) is None
    assert "may not change contracts" in gate.tool_check("fix/1-x", "skills/chat-action/SKILL.md", None, CONFIG)


def test_front_matter_and_done_when_are_read_from_the_spec(tmp_path):
    meta = gate.parse_front_matter((ROOT / "specs" / "0000-process.md").read_text())
    assert meta["status"] == "shipped" and "scripts/scope_gate.py" in meta["areas"] and meta["contracts"] == ["process"]
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_here():\n    pass\n")
    spec = gate.Spec("x", {"id": "0042", "done_when": ["tests/test_a.py::test_here", "tests/test_a.py::test_gone"]})
    assert gate.done_when_problems(spec, tmp_path) == ["done_when tests missing: tests/test_a.py::test_gone"]


def test_the_root_of_trust_cannot_be_edited_around(tmp_path, monkeypatch):
    boot = gate.Spec("specs/0000-process.md", {"id": "0000", "approval": "bootstrap"})
    assert gate.approval_problem(boot) is None  # the shipped content, as pinned
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs" / "0000-process.md").write_text("widened areas")
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    assert gate.approval_problem(boot) == "spec 0000 changed after its bootstrap approval"
    for f in ("specs/gate.json", "specs/allowed_signers", "specs/0000-process.md", "scripts/scope_gate.py"):
        assert gate.evaluate("docs/x", _c(f), None, None, CONFIG), f  # never on a docs branch
        assert any(
            "may not change contracts (process)" in p for p in gate.evaluate("chore/x", _c(f), None, None, CONFIG)
        )
    signers = gate.Change(["specs/allowed_signers"], {"specs/allowed_signers": 1})
    assert gate.first_key_only(signers, "") is True
    assert gate.first_key_only(signers, "owner@x ssh-ed25519 AAAA") is False  # later keys: a signed spec
    assert gate.first_key_only(_c("specs/allowed_signers", "alt_agi/x.py"), "") is False


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def _repo(tmp_path):
    """A throwaway checkout of 'this repo': the real gate.json, an approved but unsigned spec 0042, one commit on main."""
    repo = tmp_path / "repo"
    (repo / "specs").mkdir(parents=True)
    (repo / "specs" / "gate.json").write_text(json.dumps(CONFIG))
    (repo / "specs" / "0042-x.md").write_text(
        '---\nid: "0042"\nstatus: approved\nareas:\n  - alt_agi/services/thing.py\ncontracts:\n  - api\n---\n'
    )
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", "commit", "-qm", "base")
    return repo


def test_tool_check_judges_a_worktree_file_by_its_own_branch(tmp_path):
    repo = _repo(tmp_path)
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "fix/7-null-close", str(wt))
    # Same path, two checkouts: main refuses code; the worktree's fix branch allows it (new dir included).
    assert "editing code on main" in gate.tool_check_file(str(repo / "alt_agi" / "services" / "x.py"))
    assert gate.tool_check_file(str(wt / "alt_agi" / "services" / "new" / "x.py")) is None
    assert "may not change contracts" in gate.tool_check_file(str(wt / "skills" / "a" / "SKILL.md"))
    # A worktree on a spec branch is judged by that spec (here unsigned, so its approval does not hold).
    spec_wt = tmp_path / "spec-wt"
    _git(repo, "worktree", "add", "-q", "-b", "spec/0042-x", str(spec_wt))
    assert "spec 0042 approval does not hold" in gate.tool_check_file(str(spec_wt / "alt_agi/services/thing.py"))
    assert gate.tool_check_file(str(spec_wt / "tests" / "unit" / "test_thing.py")) is None
    # Outside any checkout of this repo (memory files, other projects): not the gate's business.
    assert gate.tool_check_file(str(tmp_path / "elsewhere" / "notes.md")) is None


def test_tool_check_refuses_feature_code_before_approval():
    draft = gate.Spec(SPEC.path, {**SPEC.meta, "status": "draft"})
    assert "not approved" in gate.tool_check("spec/0042-x", "alt_agi/services/thing.py", draft, CONFIG)
    unsigned = gate.tool_check("spec/0042-x", "alt_agi/services/thing.py", SPEC, CONFIG, "not signed by the owner")
    assert "approval does not hold (not signed by the owner)" in unsigned
    assert gate.tool_check("spec/0042-x", "alt_agi/services/thing.py", SPEC, CONFIG, None) is None
    # Tests, docs and specs never wait for the approval.
    assert gate.tool_check("spec/0042-x", "tests/unit/test_thing.py", draft, CONFIG) is None
    assert gate.tool_check("spec/0042-x", "docs/a.md", draft, CONFIG, "not signed") is None


def test_an_approval_only_branch_can_be_pushed():
    needs = gate.Spec(SPEC.path, {**SPEC.meta, "done_when": ["tests/unit/test_nowhere.py::test_missing"]})
    approval_only = _c("specs/0042-x.md", lines=2)
    assert gate.push_problems("spec/0042-x", approval_only, needs, None, CONFIG) == []
    with_code = _c("specs/0042-x.md", "alt_agi/services/thing.py")
    assert gate.push_problems("spec/0042-x", with_code, needs, None, CONFIG) == [
        "done_when tests missing: tests/unit/test_nowhere.py::test_missing"
    ]
