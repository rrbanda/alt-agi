"""implement-strategy (spec 0017): one approved StrategySpec → one agent PR on alt-backend that touches only
its own package; every GitHub call stays inside the engineer's allowlist."""

from __future__ import annotations

import json

import pytest

from alt_agi.engineer import config, tasks
from alt_agi.engineer.github import GitHub, SafetyError, check_allowed
from alt_agi.engineer.gitops import Repo
from tests.unit.test_engineer import ENG, FakeGit, FakeGitHub, _pi, deps, env, writes  # noqa: F401 — fixtures

SPEC = {
    "schema": "altoguarda.strategy-spec.v1",
    "strategy_id": "spy-trend",
    "package": "spy_trend",
    "version": "1.0.0",
    "test_vectors": [],
}
GOOD = (
    "app/strategies/spy_trend/__init__.py",
    "app/strategies/spy_trend/strategy.py",
    "app/strategies/spy_trend/spec.json",
    "app/strategies/spy_trend/test_vectors.json",
    "tests/strategies/spy_trend/test_spy_trend.py",
)


def strategy_issue(n=12, spec=None):
    body = "Approved spec.\n\n```json\n" + json.dumps(spec or SPEC) + "\n```\n"
    return {"number": n, "title": "Implement spy-trend", "body": body, "labels": [{"name": "agent-strategy"}]}


def strategy_deps(tmp, gh, git, **kw):
    d = deps(tmp, FakeGitHub(), git, **kw)
    d.strategy_github = GitHub("TEST-TOKEN", transport=gh, repo=config.STRATEGY_REPO)
    d.clone_strategy = lambda dest: Repo.clone(dest, ENG / "gitconfig", run=git, url=config.STRATEGY_CLONE_URL)
    return d


def test_implement_strategy_touches_only_its_package_on_alt_backend(env):  # noqa: F811
    gh, git = FakeGitHub(issues=[strategy_issue()]), FakeGit(changed=GOOD)
    out = tasks.implement_strategy(strategy_deps(env, gh, git))
    assert out.status == "opened", out.detail
    assert all(f"/repos/{config.STRATEGY_REPO}/" in u for _, u, _ in gh.calls)  # alt-backend only
    assert any(a[:5] == ["git", "clone", "--depth", "50", config.STRATEGY_CLONE_URL] for a in git.argvs)
    pr = next(b for m, u, b in gh.calls if m == "POST" and u.endswith("/pulls"))
    assert pr["head"] == "agent/strategy-spy-trend" and pr["base"] == "main" and "Closes #12" in pr["body"]
    assert ("POST", f"/repos/{config.STRATEGY_REPO}/issues/77/labels") in writes(gh)
    # anything outside the package (the registry, the SDK, CI) → no PR at all
    for extra in (
        "app/strategies/registry.py",
        "app/strategy_sdk/core.py",
        ".github/workflows/x.yml",
        "app/strategies/other_pkg/strategy.py",
    ):
        gh2, git2 = FakeGitHub(issues=[strategy_issue()]), FakeGit(changed=(*GOOD, extra))
        bad = tasks.implement_strategy(strategy_deps(env, gh2, git2, cap=99))
        assert bad.status == "failed" and extra in bad.detail and not writes(gh2), extra
    # a package without its test vectors or spec copy → no PR
    gh3, git3 = FakeGitHub(issues=[strategy_issue()]), FakeGit(changed=GOOD[:2])
    assert tasks.implement_strategy(strategy_deps(env, gh3, git3, cap=99)).status == "failed" and not writes(gh3)


def test_one_strategy_pr_at_a_time_and_one_per_spec(env):  # noqa: F811
    open_pr = {"number": 5, "pull_request": {}, "labels": [{"name": "agent-pr"}]}
    gh = FakeGitHub(issues=[strategy_issue()], open_prs=[open_pr])
    assert tasks.implement_strategy(strategy_deps(env, gh, FakeGit(changed=GOOD))).status == "skipped"
    gh = FakeGitHub(issues=[strategy_issue()], branch_prs={"agent/strategy-spy-trend": [{"number": 9}]})
    assert tasks.implement_strategy(strategy_deps(env, gh, FakeGit(changed=GOOD))).status == "skipped"


@pytest.mark.parametrize(
    "spec",
    [
        {**SPEC, "package": "registry"},
        {**SPEC, "package": "../x"},
        {**SPEC, "schema": "other"},
        {"package": "ok_pkg"},
    ],
)
def test_only_well_formed_specs_are_implemented(env, spec):  # noqa: F811
    assert tasks.spec_from_issue(strategy_issue(spec=spec)) is None
    gh = FakeGitHub(issues=[strategy_issue(spec=spec)])
    assert tasks.implement_strategy(strategy_deps(env, gh, FakeGit(changed=GOOD))).status == "skipped"


def test_strategy_repo_gets_the_same_allowlist_and_nothing_more():
    path = f"/repos/{config.STRATEGY_REPO}"
    check_allowed("POST", f"{path}/pulls")
    for method, p in (
        ("PUT", f"{path}/pulls/3/merge"),
        ("POST", f"{path}/pulls/3/reviews"),
        ("PATCH", f"{path}/git/refs/heads/main"),
        ("GET", "/repos/rrbanda/alt-infra/issues"),
    ):
        with pytest.raises(SafetyError):
            check_allowed(method, p)
    with pytest.raises(SafetyError):
        GitHub("t", repo="rrbanda/alt-infra")


def test_no_strategy_client_is_a_skip(env):  # noqa: F811
    d = deps(env, FakeGitHub(), FakeGit())
    assert tasks.implement_strategy(d).status == "skipped"


def test_a_rename_out_of_a_protected_file_is_caught(env):  # noqa: F811
    class RenameGit(FakeGit):
        def __call__(self, argv, cwd, env):
            if argv[:2] == ["git", "status"]:
                return "".join(f"?? {f}\n" for f in GOOD) + "R  app/strategies/registry.py -> app/strategies/spy_trend/x.py\n"
            return super().__call__(argv, cwd, env)

    gh = FakeGitHub(issues=[strategy_issue()])
    out = tasks.implement_strategy(strategy_deps(env, gh, RenameGit()))
    assert out.status == "failed" and "app/strategies/registry.py" in out.detail and not writes(gh)
