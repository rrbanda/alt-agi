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


def _repo(tmp_path, name="repo"):
    """A throwaway checkout of 'this repo': the real gate.json, an approved but unsigned spec 0042, one commit on main."""
    repo = tmp_path / name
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


# ── spec 0010: a merge of main into a work branch is judged like the push ─────

_ID = ("-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false")
BASE = {
    "CHANGELOG.md": "one\ntwo\nthree\n",
    "alt_agi/main.py": "app = 1\n",
    "alt_agi/other.py": "other = 1\n",
    "alt_agi/config/x.py": "x = 1\n",
    "alt_agi/services/thing.py": "thing = 1\n",
}
THING = "alt_agi/services/thing.py"


def _g(repo, *args, check=True) -> str:
    out = subprocess.run(["git", "-C", str(repo), *_ID, *args], check=check, capture_output=True, text=True)
    return out.stdout.strip()


def _commit(repo, files: dict[str, str]) -> None:
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    _g(repo, "add", "-A")
    _g(repo, "commit", "-qm", "c")


def _origin(repo, ref="main") -> None:
    """What a fetch does to this clone's view of main."""
    _g(repo, "update-ref", "refs/remotes/origin/main", _g(repo, "rev-parse", ref))


def _point(monkeypatch, repo) -> None:
    monkeypatch.setattr(gate, "ROOT", repo)
    monkeypatch.setattr(gate, "CONFIG", repo / "specs" / "gate.json")
    monkeypatch.setattr(gate, "SIGNERS", repo / "specs" / "allowed_signers")  # none: unsigned test repo


def _against_head() -> gate.Change:
    return gate._numstat(["diff", "--cached", "--numstat"])


def _diverged(tmp_path, branch="spec/0042-x", name="repo", own=None):
    """BASE on main; `branch` edits THING (+ `own`); main then edits alt_agi/main.py. origin/main = main."""
    repo = _repo(tmp_path, name)
    _commit(repo, BASE)
    _g(repo, "checkout", "-qb", branch)
    _commit(repo, {THING: "thing = 2\n", **(own or {})})
    _g(repo, "checkout", "-q", "main")
    _commit(repo, {"alt_agi/main.py": "app = 2\n"})
    _origin(repo)
    _g(repo, "checkout", "-q", branch)
    return repo


def _conflict(tmp_path, monkeypatch, branch="spec/0042-x", name="repo", own=None):
    """main and `branch` both edit CHANGELOG.md's first line; main also edits two out-of-area files. Returns
    the repo mid-merge of origin/main with the conflict resolved and staged."""
    repo = _repo(tmp_path, name)
    _commit(repo, BASE)
    _g(repo, "checkout", "-qb", branch)
    _commit(repo, {"CHANGELOG.md": "branch\ntwo\nthree\n", THING: "thing = 2\n", **(own or {})})
    _g(repo, "checkout", "-q", "main")
    _commit(repo, {"CHANGELOG.md": "main\ntwo\nthree\n", "alt_agi/main.py": "app = 2\n", "alt_agi/other.py": "o = 2\n"})
    _origin(repo)
    _g(repo, "checkout", "-q", branch)
    _g(repo, "merge", "origin/main", check=False)
    assert "CHANGELOG.md" in _g(repo, "diff", "--name-only", "--diff-filter=U")  # a real conflict
    (repo / "CHANGELOG.md").write_text("branch\nmain\ntwo\nthree\n")
    _g(repo, "add", "CHANGELOG.md")
    _point(monkeypatch, repo)
    return repo


def test_a_merge_of_main_is_judged_like_the_push(tmp_path, monkeypatch):
    repo = _conflict(tmp_path, monkeypatch)
    assert "alt_agi/main.py" in _against_head().files  # what --staged judged before spec 0010
    change = gate.staged_change()
    assert change.files == ["CHANGELOG.md", THING]
    assert gate.evaluate("spec/0042-x", change, gate.find_spec("0042"), None, CONFIG) == []
    _g(repo, "commit", "-q", "--no-edit")
    pushed = gate.range_change("origin/main")
    assert (pushed.files, pushed.lines) == (change.files, change.lines)

    # Octopus: main holds a merge of two commits, neither an ancestor of the other; the branch merges both.
    octo = _repo(tmp_path, "octopus")
    _commit(octo, BASE)
    _g(octo, "checkout", "-qb", "spec/0042-x")
    _commit(octo, {THING: "thing = 2\n"})
    for side, path in (("m1", "alt_agi/main.py"), ("m2", "alt_agi/other.py")):
        _g(octo, "checkout", "-qb", side, "main")
        _commit(octo, {path: "changed = 1\n"})
    _g(octo, "checkout", "-q", "main")
    _g(octo, "merge", "-q", "--no-ff", "--no-edit", "m1", "m2")
    _origin(octo)
    _g(octo, "checkout", "-q", "spec/0042-x")
    _g(octo, "merge", "--no-commit", "m1", "m2")
    _point(monkeypatch, octo)
    merge_head = Path(_g(octo, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"))
    assert len(merge_head.read_text().split()) == 2
    staged = gate.staged_change()
    assert THING in staged.files and staged != _against_head()
    # m1 and m2 are both best common ancestors of main and the merge (criss-cross): git picks one base, so
    # the other parent's file stays in the set, exactly as `--range origin/main` judges it after the commit.
    assert len(set(staged.files) - {THING}) <= 1
    _g(octo, "commit", "-q", "--no-edit")
    pushed = gate.range_change("origin/main")
    assert (pushed.files, pushed.lines) == (staged.files, staged.lines)

    # The same conflict merge on a fix branch counts only the fix's own lines.
    _conflict(tmp_path, monkeypatch, "fix/7-x", "fix", own={"tests/unit/test_x.py": "def test_x():\n    pass\n"})
    fix = gate.staged_change()
    assert fix.files == ["CHANGELOG.md", THING, "tests/unit/test_x.py"]
    assert gate._code_lines(fix, CONFIG) == 2
    assert gate.evaluate("fix/7-x", fix, None, None, CONFIG) == []


def test_a_merge_still_refuses_the_branchs_own_out_of_area_edits(tmp_path, monkeypatch):
    repo = _conflict(tmp_path, monkeypatch)
    (repo / "alt_agi/main.py").write_text("app = 3\n")  # differs from main's version
    (repo / "alt_agi/other.py").write_text(BASE["alt_agi/other.py"])  # main's change reverted
    (repo / "alt_agi/config/x.py").write_text("x = 2\n")  # an undeclared contract (settings)
    _g(repo, "add", "-A")
    change = gate.staged_change()
    assert {"alt_agi/main.py", "alt_agi/other.py", "alt_agi/config/x.py"} <= set(change.files)
    problems = gate.evaluate("spec/0042-x", change, gate.find_spec("0042"), None, CONFIG)
    outside = next(p for p in problems if "outside spec 0042's areas" in p)
    assert all(f in outside for f in ("alt_agi/main.py", "alt_agi/other.py", "alt_agi/config/x.py"))
    assert any("contract change not declared in spec 0042: settings" in p for p in problems)


def test_a_merge_of_another_branch_is_judged_against_head(tmp_path, monkeypatch):
    repo = _diverged(tmp_path)
    _g(repo, "checkout", "-qb", "other", "main~1")
    _commit(repo, {"alt_agi/other.py": "other = 2\n"})  # not in origin/main
    _g(repo, "checkout", "-q", "spec/0042-x")
    _point(monkeypatch, repo)
    for heads in (["other"], ["origin/main", "other"]):  # the branch alone, and an octopus with main
        _g(repo, "merge", "--no-commit", "--no-ff", *heads)
        change = gate.staged_change()
        assert change == _against_head() and "alt_agi/other.py" in change.files
        problems = gate.evaluate("spec/0042-x", change, gate.find_spec("0042"), None, CONFIG)
        assert any("outside spec 0042's areas" in p and "alt_agi/other.py" in p for p in problems)
        _g(repo, "merge", "--abort")


def test_a_merge_past_a_stale_origin_main_refuses_and_says_fetch(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    _commit(repo, BASE)
    _origin(repo)
    _g(repo, "checkout", "-qb", "fix/7-x")
    _commit(repo, {THING: "thing = 2\n", "tests/unit/test_x.py": "def test_x():\n    pass\n"})
    _g(repo, "checkout", "-q", "main")
    _commit(repo, {"alt_agi/config/x.py": "x = 2\n"})  # newer than this clone's origin/main
    newer = _g(repo, "rev-parse", "main")
    _g(repo, "checkout", "-q", "fix/7-x")
    _g(repo, "merge", "--no-commit", newer)
    _point(monkeypatch, repo)
    assert gate.staged_change() == _against_head()
    assert gate.main(["--staged"]) == 1
    err = capsys.readouterr().err
    assert "may not change contracts (settings)" in err
    assert f"`{newer[:9]}` is not in origin/main as this clone last fetched it" in err
    assert "git fetch origin main" in err
    _origin(repo)  # the fetch: the same staged merge now passes, without redoing it
    assert gate.staged_change().files == [THING, "tests/unit/test_x.py"]
    assert gate.main(["--staged"]) == 0


def test_without_origin_main_a_merge_is_judged_against_head(tmp_path, monkeypatch, capsys):
    repo = _diverged(tmp_path)
    _g(repo, "update-ref", "-d", "refs/remotes/origin/main")
    _g(repo, "merge", "--no-commit", "main")
    _point(monkeypatch, repo)
    for local in (None, "tag", "branch"):  # a local tag / branch named origin/main is not origin/main
        if local:
            _g(repo, local, "origin/main", "main")
        change = gate.staged_change()
        assert change == _against_head() and "alt_agi/main.py" in change.files
        assert gate.main(["--staged"]) == 1
        err = capsys.readouterr().err
        assert "alt_agi/main.py" in err and "origin/main is missing" in err and "git fetch origin main" in err
    _g(repo, "merge", "--abort")
    _g(repo, "tag", "-d", "origin/main")
    _g(repo, "branch", "-D", "origin/main")

    # Unrelated histories: an orphan branch merging main has no merge base with it.
    _origin(repo)
    _g(repo, "checkout", "-q", "--orphan", "lonely")
    _g(repo, "rm", "-r", "-f", "-q", ".")
    _commit(repo, {"README.md": "alone\n"})
    _g(repo, "merge", "--no-commit", "--allow-unrelated-histories", "main")
    assert _g(repo, "merge-base", "refs/remotes/origin/main", "HEAD", check=False) == ""
    change = gate.staged_change()
    assert change == _against_head() and "alt_agi/main.py" in change.files


def test_a_forged_or_unusable_merge_head_hides_nothing(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    _commit(repo, BASE)
    _origin(repo)
    _g(repo, "checkout", "-qb", "spec/0042-x")
    (repo / "alt_agi/main.py").write_text("app = 2\n")
    _g(repo, "add", "-A")
    _point(monkeypatch, repo)
    merge_head = Path(_g(repo, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"))
    merge_head.write_text(_g(repo, "rev-parse", "refs/remotes/origin/main") + "\n")  # by hand, no merge
    change = gate.staged_change()
    assert "alt_agi/main.py" in change.files
    problems = gate.evaluate("spec/0042-x", change, gate.find_spec("0042"), None, CONFIG)
    assert any("outside spec 0042's areas: alt_agi/main.py" in p for p in problems)
    for forged in ("0" * 40, _g(repo, "rev-parse", "HEAD^{tree}"), ""):  # unknown id, not a commit, empty
        merge_head.write_text(f"{forged}\n" if forged else "")
        assert gate.staged_change() == _against_head()
        assert gate.main(["--staged"]) == 1
        err = capsys.readouterr().err
        assert "outside spec 0042's areas: alt_agi/main.py" in err
        assert "git fetch origin main" not in err


def test_a_merge_keeps_the_branchs_approved_spec_valid(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    spec = "specs/0042-x.md"
    head = (repo / spec).read_text()
    body = "".join(f"\nsection {i}\n" for i in range(8))
    _commit(repo, {**BASE, spec: head + body})
    _g(repo, "checkout", "-qb", "spec/0042-x")
    _commit(repo, {spec: head + body.replace("section 7", "section 7 approved")})  # as the approval commit does
    _g(repo, "checkout", "-q", "main")
    _commit(repo, {"alt_agi/main.py": "app = 2\n"})
    _origin(repo)
    _g(repo, "checkout", "-q", "spec/0042-x")
    _g(repo, "merge", "--no-commit", "origin/main")
    _point(monkeypatch, repo)
    assert spec in gate.staged_change().files
    assert gate.main(["--staged"]) == 1
    problems = [line for line in capsys.readouterr().err.splitlines() if line.startswith("  - ")]
    assert len(problems) == 1 and "approval does not hold: no allowed signers" in problems[0]
    _g(repo, "merge", "--abort")

    # A merge that brings in main's change to this spec is still refused as an edited spec.
    _g(repo, "checkout", "-q", "main")
    _commit(repo, {spec: head + body.replace("section 0", "section 0 widened")})
    _origin(repo)
    _g(repo, "checkout", "-q", "spec/0042-x")
    _g(repo, "merge", "--no-commit", "origin/main")
    assert gate.main(["--staged"]) == 1
    assert "the spec has uncommitted edits" in capsys.readouterr().err


def test_an_ordinary_commit_is_judged_against_head(tmp_path, monkeypatch):
    repo = _diverged(tmp_path)  # the branch is behind main
    (repo / "alt_agi/other.py").write_text("other = 2\n")
    _g(repo, "add", "-A")
    _point(monkeypatch, repo)
    change = gate.staged_change()
    assert change == _against_head() and change.files == ["alt_agi/other.py"]


# ── spec 0012: the pre-push hook and CI judge against the full remote-tracking ref ──


def test_pre_push_judges_against_the_full_origin_main_ref(tmp_path):
    """#132: a local branch (or tag) named origin/main must never stand in for refs/remotes/origin/main.
    Runs this repo's real .githooks/pre-push in a throwaway repo (no remote: its fetch fails quietly)."""
    repo = _repo(tmp_path)
    (repo / "scripts").mkdir()
    (repo / "scripts" / "scope_gate.py").write_text((ROOT / "scripts" / "scope_gate.py").read_text())
    before_code = _g(repo, "rev-parse", "HEAD")
    _commit(repo, {"alt_agi/x.py": "x = 1\n"})  # code on main
    _origin(repo)  # refs/remotes/origin/main = main's tip
    _g(repo, "branch", "origin/main", before_code)  # a local branch shadowing the bare name
    _g(repo, "checkout", "-q", "-b", "docs/x", "main")
    _commit(repo, {"docs/a.md": "notes\n"})

    def push(*cmd: str) -> subprocess.CompletedProcess:
        return subprocess.run(list(cmd), cwd=repo, input="", capture_output=True, text=True, check=False)

    hook = push("sh", str(ROOT / ".githooks" / "pre-push"))
    assert hook.returncode == 0 and "scope gate: ok" in hook.stdout, hook.stderr
    old = push(sys.executable, "scripts/scope_gate.py", "--range", "origin/main")  # the hook before 0012
    assert old.returncode == 1 and "alt_agi/x.py" in old.stderr
    _g(repo, "tag", "origin/main", before_code)  # a tag shadows it too (tags win over branches)
    hook = push("sh", str(ROOT / ".githooks" / "pre-push"))
    assert hook.returncode == 0 and "scope gate: ok" in hook.stdout, hook.stderr


def test_ci_judges_against_the_full_remote_ref():
    """Spec 0012: the CI scope-gate job picks the gate and the range from refs/remotes/origin/<base>, so a
    repository tag named origin/main never stands in for it."""
    text = (ROOT / ".github" / "workflows" / "build.yml").read_text()
    job = text.split("Scope gate (the base branch's gate", 1)[1].split("\n      - name:", 1)[0]
    assert "BASE: refs/remotes/origin/${{ github.base_ref }}" in job
    assert "BASE: origin/" not in job
    shows = [line for line in job.splitlines() if "git show" in line]
    ranges = [line for line in job.splitlines() if "--range" in line]
    assert shows and all('"$BASE:' in line for line in shows)
    assert ranges and all('--range "$BASE"' in line for line in ranges)
