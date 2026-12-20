"""The Pi engineer runner: GitHub allowlist, human gate, caps, idempotency, dry-run, never main,
token redaction, models.json without secrets, scheduler times, graduation candidates, contract."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from alt_agi.engineer import config, pi, scheduler, tasks
from alt_agi.engineer.github import GitHub, SafetyError, check_allowed
from alt_agi.engineer.gitops import Repo, check_branch
from alt_agi.engineer.redact import redact

ROOT = Path(__file__).resolve().parents[2]
ENG = ROOT / "engineer"
ET = ZoneInfo("America/New_York")


# ── fakes ─────────────────────────────────────────────────────────────────────


class FakeGitHub:
    """Records every request; serves issues / open agent PRs / branch PRs."""

    def __init__(self, issues=(), open_prs=(), branch_prs=None):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.issues, self.open_prs, self.branch_prs = list(issues), list(open_prs), branch_prs or {}

    def __call__(self, method, url, body, headers):
        assert headers["Authorization"] == "Bearer TEST-TOKEN"
        self.calls.append((method, url, body))
        path = url.split("api.github.com", 1)[1].split("?")[0]
        if method == "GET" and path.endswith("/issues"):
            return self.open_prs if "labels=agent-pr" in url else self.issues
        if method == "GET" and path.endswith("/pulls"):
            head = url.split("head=")[1].split("&")[0].replace("%3A", ":").replace("%2F", "/")
            return self.branch_prs.get(head.split(":", 1)[1], [])
        if method == "POST" and path.endswith("/pulls"):
            return {"number": 77, "html_url": "https://github.com/rrbanda/alt-agi/pull/77"}
        return {}


class FakeGit:
    """Stands in for `git` (and `rm`): records argv, reports a configurable `status --porcelain`."""

    def __init__(self, changed=("alt_agi/x.py", "tests/unit/test_x.py")):
        self.argvs: list[list[str]] = []
        self.changed = changed

    def __call__(self, argv, cwd, env):
        self.argvs.append(list(argv))
        assert "GIT_CONFIG_GLOBAL" in env
        if argv[:2] == ["git", "status"]:
            return "".join(f"?? {f}\n" for f in self.changed)
        return ""


def issue(n, labels=("agent-finding", "agent-fix"), title="Freshness check wrong", body="observed vs expected"):
    return {"number": n, "title": title, "body": body, "labels": [{"name": x} for x in labels]}


def _pi(final="## What\nfixed\n## Why\nbug\n## Tests\nok\n## Notes\nnone", code=0):
    calls = []

    def run(cmd, cwd, env, timeout):
        calls.append((list(cmd), dict(env)))
        msg = {"role": "assistant", "content": [{"type": "text", "text": final}]}
        return code, json.dumps({"type": "agent_end", "messages": [msg]}) + "\n"

    run.calls = calls
    return run


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.example.invalid/v1")
    monkeypatch.setenv("LLM_MODEL", "m")
    monkeypatch.setenv("LLM_API_KEY", "SENTINEL-KEY-1234567890")
    monkeypatch.setenv("ENGINEER_WORK_DIR", str(tmp_path / "work"))
    return tmp_path


def deps(tmp, gh: FakeGitHub, git: FakeGit, pi_run=None, tests_ok=True, now=None, cap=1):
    settings = config.Settings(
        work_dir=tmp / "work",
        netrc=tmp / "netrc",
        git_config=ENG / "gitconfig",
        daily_cap=cap,
        pi_timeout=60,
        paused_env=False,
        public_skills=tmp / "public",
    )
    return tasks.Deps(
        settings=settings,
        github=GitHub("TEST-TOKEN", transport=gh),
        prompts_dir=ENG / "prompts",
        app_engineer_dir=ENG,
        clone=lambda dest: Repo.clone(dest, ENG / "gitconfig", run=git),
        pi_run=pi_run or _pi(),
        tests=lambda repo, changed: (tests_ok, "runner checks ok"),
        now=lambda: now or datetime(2026, 12, 21, 18, 30, tzinfo=ET),
    )


def writes(gh: FakeGitHub):
    return [(m, u.split("api.github.com", 1)[1].split("?")[0]) for m, u, _ in gh.calls if m != "GET"]


def pr_writes(gh: FakeGitHub):
    """Writes other than status comments on the handoff issue."""
    return [w for w in writes(gh) if not w[1].endswith("/comments")]


def comments(gh: FakeGitHub):
    return [(u.split("/issues/")[1].split("/")[0], b["body"]) for m, u, b in gh.calls if u.endswith("/comments")]


# ── GitHub allowlist ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PUT", "/repos/rrbanda/alt-agi/pulls/5/merge"),
        ("POST", "/repos/rrbanda/alt-agi/pulls/5/reviews"),
        ("POST", "/repos/rrbanda/alt-agi/pulls/5/merge"),
        ("PATCH", "/repos/rrbanda/alt-agi/git/refs/heads/main"),
        ("POST", "/graphql"),
        ("GET", "/repos/rrbanda/alt-infra/issues"),
        ("PATCH", "/repos/rrbanda/alt-agi/issues/comments/5"),
        ("POST", "/repos/rrbanda/alt-infra/issues/5/comments"),
        ("PUT", "/repos/rrbanda/alt-agi/rulesets/1"),
    ],
)
def test_github_client_refuses_everything_outside_the_allowlist(method, path):
    with pytest.raises(SafetyError):
        check_allowed(method, path)


def test_open_pr_only_from_agent_branches_and_labels_it():
    gh = FakeGitHub()
    with pytest.raises(SafetyError):
        GitHub("TEST-TOKEN", transport=gh).open_pr("main", "t", "b")
    GitHub("TEST-TOKEN", transport=gh).open_pr("agent/fix-1-x", "t", "b")
    assert writes(gh) == [("POST", "/repos/rrbanda/alt-agi/pulls"), ("POST", "/repos/rrbanda/alt-agi/issues/77/labels")]
    assert gh.calls[1][2] == {"labels": ["agent-pr"]} and gh.calls[0][2]["base"] == "main"


@pytest.mark.parametrize("branch", ["main", "master", "feature/x", "agent/", "agent/../main", "agent/X UPPER"])
def test_branch_guard(branch):
    with pytest.raises(SafetyError):
        check_branch(branch)


# ── fix-pr ────────────────────────────────────────────────────────────────────


def test_fix_pr_opens_one_pr_for_the_human_approved_issue(env):
    gh, git, pi_run = FakeGitHub(issues=[issue(5)]), FakeGit(), _pi()
    out = tasks.fix_pr(deps(env, gh, git, pi_run))
    assert out.status == "opened" and out.pr_url.endswith("/pull/77")
    assert pr_writes(gh) == [("POST", "/repos/rrbanda/alt-agi/pulls"), ("POST", "/repos/rrbanda/alt-agi/issues/77/labels")]
    pr_body = next(b for m, u, b in gh.calls if m == "POST" and u.split("?")[0].endswith("/pulls"))
    assert pr_body["head"] == "agent/fix-5-freshness-check-wrong" and "Fixes #5" in pr_body["body"]
    assert "never merges" in pr_body["body"]
    pushes = [a for a in git.argvs if a[:2] == ["git", "push"]]
    assert pushes == [["git", "push", "origin", "HEAD:refs/heads/agent/fix-5-freshness-check-wrong"]]
    assert not any("main" in " ".join(a) for a in pushes)
    # the issue text reached Pi wrapped as untrusted data
    prompt = pi_run.calls[0][0][-1]
    assert "UNTRUSTED DATA" in prompt and "Freshness check wrong" in prompt


def test_pi_runs_without_github_credentials(env, monkeypatch):
    monkeypatch.setenv("GH_NETRC", "/opt/engineer-secrets/netrc")
    gh, pi_run = FakeGitHub(issues=[issue(5)]), _pi()
    tasks.fix_pr(deps(env, gh, FakeGit(), pi_run))
    pi_env = pi_run.calls[0][1]
    assert "GH_NETRC" not in pi_env and pi_env["GIT_CONFIG_GLOBAL"].endswith("gitconfig.pi")
    pi_cfg = "\n".join(ln for ln in (ENG / "gitconfig.pi").read_text().splitlines() if not ln.startswith("#"))
    assert "[credential" not in pi_cfg and "helper" not in pi_cfg
    assert pi_env["PI_OFFLINE"] == "1"


def test_only_issues_with_both_labels(env):
    gh = FakeGitHub(issues=[issue(6, labels=("agent-finding",))])  # served by mistake: still refused
    out = tasks.fix_pr(deps(env, gh, FakeGit()))
    assert out.status == "skipped" and pr_writes(gh) == []


def test_at_most_two_open_agent_prs(env):
    prs = [{"number": 1, "pull_request": {}}, {"number": 2, "pull_request": {}}]
    gh = FakeGitHub(issues=[issue(5)], open_prs=prs)
    out = tasks.fix_pr(deps(env, gh, FakeGit()))
    assert out.status == "skipped" and "2 open agent PRs" in out.detail and pr_writes(gh) == []


def test_one_pr_per_issue_ever(env):
    gh = FakeGitHub(issues=[issue(5)], branch_prs={"agent/fix-5-freshness-check-wrong": [{"number": 9}]})
    assert tasks.fix_pr(deps(env, gh, FakeGit())).status == "skipped"
    open_ref = [{"number": 3, "pull_request": {}, "body": "Fixes #5"}]
    gh2 = FakeGitHub(issues=[issue(5)], open_prs=open_ref)
    assert tasks.fix_pr(deps(env, gh2, FakeGit())).status == "skipped" and pr_writes(gh2) == []


def test_daily_cap(env):
    d = deps(env, FakeGitHub(issues=[issue(5)]), FakeGit())
    assert tasks.fix_pr(d).status == "opened"
    gh2 = FakeGitHub(issues=[issue(8)])
    out = tasks.fix_pr(deps(env, gh2, FakeGit()))
    assert out.status == "skipped" and "cap" in out.detail and pr_writes(gh2) == []


def test_dry_run_makes_no_writes(env):
    gh, git = FakeGitHub(issues=[issue(5)]), FakeGit()
    out = tasks.fix_pr(deps(env, gh, git), dry_run=True)
    assert out.status == "dry-run" and pr_writes(gh) == []
    assert not any(a[:2] in (["git", "push"], ["git", "commit"]) or "commit" in a for a in git.argvs)


@pytest.mark.parametrize(
    ("pi_run", "expect"),
    [
        (_pi(final="NO_PR: cannot reproduce"), "declined"),
        (_pi(code=124), "failed"),
    ],
)
def test_no_pr_when_pi_declines_or_times_out(env, pi_run, expect):
    gh = FakeGitHub(issues=[issue(5)])
    assert tasks.fix_pr(deps(env, gh, FakeGit(), pi_run)).status == expect and pr_writes(gh) == []


@pytest.mark.parametrize(
    "path",
    [".github/workflows/build.yml", "quality/baseline.json", "alt_agi/storage/migrations/m0007_agent_runs.py", ".env"],
)
def test_no_pr_when_forbidden_paths_change(env, path):
    gh = FakeGitHub(issues=[issue(5)])
    out = tasks.fix_pr(deps(env, gh, FakeGit(changed=("alt_agi/x.py", path))))
    assert out.status == "failed" and "forbidden" in out.detail and pr_writes(gh) == []


def test_no_pr_when_runner_checks_fail_or_no_changes(env):
    gh = FakeGitHub(issues=[issue(5)])
    assert tasks.fix_pr(deps(env, gh, FakeGit(), tests_ok=False)).status == "failed"
    assert tasks.fix_pr(deps(env, gh, FakeGit(changed=()))).status == "skipped" and pr_writes(gh) == []


# ── skill graduation ──────────────────────────────────────────────────────────


def _public(tmp: Path) -> Path:
    pub = tmp / "public"
    for name, text in {
        "bundled-x": "bundled",
        "agent-tip": "Check VIX term structure before the open.",
        "private-tip": "Our account P&L dropped; reduce positions.",
        "user-made": "manual",
    }.items():
        (pub / name).mkdir(parents=True)
        (pub / name / "SKILL.md").write_text(text)
    (pub / ".bundled_manifest").write_text("bundled-x:abc\n")
    (pub / ".curator_ledger.jsonl").write_text(
        "\n".join(
            json.dumps(e)
            for e in [
                {"skill": "agent-tip", "actor": "agent", "ts": "2026-12-18"},
                {"skill": "private-tip", "actor": "agent", "ts": "2026-12-19"},
                {"skill": "bundled-x", "actor": "agent", "ts": "2026-12-19"},
                {"skill": "user-made", "actor": "user", "ts": "2026-12-19"},
            ]
        )
    )
    return pub


def test_graduation_candidates_are_agent_authored_and_not_bundled(tmp_path):
    assert tasks.graduation_candidates(_public(tmp_path)) == ["private-tip", "agent-tip"]


def test_graduation_skips_private_content_and_opens_one_pr(env):
    _public(env)
    gh, pi_run = FakeGitHub(), _pi()
    out = tasks.skill_graduation(deps(env, gh, FakeGit(changed=("docs/proposed-skills/agent-tip.md",)), pi_run))
    assert out.status == "opened"
    assert gh.calls[-2][2]["head"] == "agent/skill-agent-tip"
    assert pi_run.calls and all("reduce positions" not in c[0][-1] for c in pi_run.calls)  # private never reached Pi


# ── Pi wiring, redaction, scheduler, contract ─────────────────────────────────


def test_models_json_has_no_secret(env, tmp_path):
    agent = pi.write_agent_dir(tmp_path / "agent", "rules")
    text = (agent / "models.json").read_text()
    assert "SENTINEL-KEY" not in text and json.loads(text)["providers"]["altagi"]["apiKey"] == "LLM_API_KEY"


def test_pi_argv_flags():
    cmd = pi.argv("do it")
    for flag in ("-p", "--no-session", "--no-extensions", "--no-skills", "--no-prompt-templates", "--no-themes"):
        assert flag in cmd
    assert cmd[cmd.index("--mode") + 1] == "json" and cmd[cmd.index("--provider") + 1] == "altagi"


def test_redaction():
    s = redact(
        "ghs_abcdefghijklmnop github_pat_11AAAA_bbbbbbbbbb Bearer abc.def-ghi_123456 "
        "https://x-access-token:secretvalue123@github.com sk-abcdefghijklmnopqrstu"
    )
    for leaked in ("ghs_abcdef", "github_pat_11", "abc.def-ghi", "secretvalue123", "sk-abcdefghijk"):
        assert leaked not in s


def test_scheduler_next_runs_in_et_across_dst():
    tz, jobs = scheduler.load(ENG / "schedule.toml")
    fix = next(j for j in jobs if j.task == "fix-pr")
    grad = next(j for j in jobs if j.task == "skill-graduation")
    fri_evening = datetime(2026, 12, 18, 19, 0, tzinfo=tz)
    assert scheduler.next_run(fix, fri_evening, tz) == datetime(2026, 12, 21, 18, 30, tzinfo=tz)
    assert scheduler.next_run(grad, fri_evening, tz) == datetime(2026, 12, 19, 10, 0, tzinfo=tz)
    spring = scheduler.next_run(fix, datetime(2027, 3, 13, 12, 0, tzinfo=tz), tz)  # DST starts 2027-03-14
    assert spring == datetime(2027, 3, 15, 18, 30, tzinfo=tz) and spring.utcoffset().total_seconds() == -4 * 3600


def test_scheduler_loop_runs_due_jobs_and_honours_pause():
    clock = [datetime(2026, 12, 21, 18, 29, 30, tzinfo=ET)]
    ran: list[str] = []

    def sleep(seconds):
        from datetime import timedelta

        clock[0] += timedelta(seconds=seconds)

    scheduler.loop(
        ENG / "schedule.toml",
        ran.append,
        paused=lambda: False,
        clock=scheduler.Clock(lambda: clock[0], sleep),
        iterations=4,
    )
    assert ran == ["fix-pr"]
    ran.clear()
    clock[0] = datetime(2026, 12, 21, 18, 29, 30, tzinfo=ET)
    scheduler.loop(
        ENG / "schedule.toml",
        ran.append,
        paused=lambda: True,
        clock=scheduler.Clock(lambda: clock[0], sleep),
        iterations=4,
    )
    assert ran == []


def test_engineer_contract_is_current():
    run = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "gen_engineer_contract.py"), "--check"], capture_output=True, text=True
    )
    assert run.returncode == 0, run.stderr
    c = json.loads((ROOT / "contracts" / "engineer-deploy-contract.json").read_text())
    assert c["images"] == ["alt-agi-engineer"] and c["env"]["LLM_API_KEY"] == {
        "source": "direct",
        "description": config.ENV_SPEC["LLM_API_KEY"][2],
        "secret": True,
    }
    assert c["pi"]["version"] == json.loads((ENG / "package.json").read_text())["dependencies"][c["pi"]["package"]]


def test_pi_is_pinned_exactly_with_a_lockfile():
    pkg = json.loads((ENG / "package.json").read_text())
    version = pkg["dependencies"]["@mariozechner/pi-coding-agent"]
    assert version[0].isdigit()  # exact, no ^ / ~
    lock = json.loads((ENG / "package-lock.json").read_text())
    assert lock["packages"]["node_modules/@mariozechner/pi-coding-agent"]["version"] == version


def test_containerfile_installs_from_the_lockfile_and_ships_the_contract():
    text = (ROOT / "Containerfile.engineer").read_text()
    assert "npm ci" in text and "--ignore-scripts" in text and "USER node" in text
    assert "contracts/engineer-deploy-contract.json ./contracts/deploy-contract.json" in text
    assert "COPY --chown=root:root alt_agi/engineer/" in text and "COPY . " not in text


def test_engineer_package_is_stdlib_only():
    import ast

    stdlib = set(sys.stdlib_module_names) | {"__future__", "alt_agi"}
    for path in (ROOT / "alt_agi" / "engineer").glob("*.py"):
        tree = ast.parse(path.read_text())
        top = {n.names[0].name.split(".")[0] for n in tree.body if isinstance(n, ast.Import)}
        top |= {n.module.split(".")[0] for n in tree.body if isinstance(n, ast.ImportFrom) and n.module}
        assert top <= stdlib, (path.name, top - stdlib)


def test_fix_pr_posts_status_comments_on_the_handoff_issue(env):
    """alt-infra's bridge mirrors these into #engineering; the engineer holds no Mattermost credential."""
    gh = FakeGitHub(issues=[issue(5)])
    assert tasks.fix_pr(deps(env, gh, FakeGit())).status == "opened"
    [(n1, started), (n2, done)] = comments(gh)
    assert n1 == n2 == "5" and "started" in started and "PR opened: https://github.com/rrbanda/alt-agi/pull/77" in done
    declined = FakeGitHub(issues=[issue(6)])
    tasks.fix_pr(deps(env, declined, FakeGit(), _pi(final="NO_PR: ping @someone, cannot reproduce"), cap=5))
    text = comments(declined)[-1][1]
    assert "declined, no PR" in text and "@someone" not in text and "@\u200bsomeone" in text   # no mentions
    dry = FakeGitHub(issues=[issue(7)])
    tasks.fix_pr(deps(env, dry, FakeGit(), cap=5), dry_run=True)
    assert comments(dry) == []


def test_status_comments_carry_no_test_logs(env):
    gh = FakeGitHub(issues=[issue(5)])
    tasks.fix_pr(deps(env, gh, FakeGit(), tests_ok=False))
    text = comments(gh)[-1][1]
    assert "failed, no PR: runner checks failed (no PR):" in text and "runner checks ok" not in text
