"""The two engineer tasks. Every GitHub-facing decision is deterministic code here; Pi only edits."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from alt_agi.engineer import config, pi
from alt_agi.engineer.github import GitHub, references_issue
from alt_agi.engineer.gitops import Repo, slug
from alt_agi.engineer.redact import redact
from alt_agi.engineer.state import ET, State, et_day

PRIVATE_HINTS = re.compile(
    r"(?i)\b(p&l|pnl|positions?|orders?|fills?|account|shares?|paper[- ]trad|live trad|realized|unrealized)\b"
)
FOOTER = "_Authored by the alt-agi engineer agent (Pi); needs human review. The agent never merges._"


def _default_tests(repo: Path, changed: list[str]) -> tuple[bool, str]:
    """Targeted checks the runner itself runs (CI runs everything on the PR)."""
    if shutil.which("uv") is None:
        return True, "runner: uv not available here; CI runs the full suite on the PR"
    py = [f for f in changed if f.endswith(".py")]
    tests = [f for f in py if f.startswith("tests/")]
    lines: list[str] = []
    ok = True
    for argv in ([["uv", "run", "ruff", "check", *py]] if py else []) + (
        [["uv", "run", "pytest", "-q", *tests]] if tests else []
    ):
        proc = subprocess.run(argv, cwd=repo, capture_output=True, text=True, timeout=1500, check=False)
        ok = ok and proc.returncode == 0
        tail = (proc.stdout or proc.stderr).strip().splitlines()[-1:] or [""]
        lines.append(f"`{' '.join(argv[:4])} …` → exit {proc.returncode}: {redact(tail[0])[:200]}")
    return ok, "\n".join(lines) or "runner: no Python files changed"


@dataclass
class Deps:
    settings: config.Settings
    github: GitHub
    prompts_dir: Path
    app_engineer_dir: Path
    clone: Callable[[Path], Repo] = field(default=lambda dest: Repo.clone(dest, config.load().git_config))
    pi_run: pi.PromptRun | None = None
    tests: Callable[[Path, list[str]], tuple[bool, str]] = _default_tests
    now: Callable[[], datetime] = field(default=lambda: datetime.now(ET))
    # Strategy Lab (spec 0017): the alt-backend client and clone for implement-strategy (None = not configured)
    strategy_github: GitHub | None = None
    clone_strategy: Callable[[Path], Repo] = field(
        default=lambda dest: Repo.clone(dest, config.load().git_config, url=config.STRATEGY_CLONE_URL)
    )


@dataclass
class Outcome:
    task: str
    status: str  # opened | dry-run | skipped | declined | failed
    detail: str
    pr_url: str = ""
    data: dict[str, Any] = field(default_factory=dict)


def _fill(template: str, **values: str) -> str:
    for key, value in values.items():
        template = template.replace("{" + key + "}", value)
    return template


def _cap_reached(deps: Deps, task: str) -> bool:
    return (
        State(deps.settings.work_dir / "state" / "engineer.json").count(task, et_day(deps.now()))
        >= deps.settings.daily_cap
    )


def _run_pi(deps: Deps, repo: Repo, prompt: str) -> pi.PiResult:
    agent_dir = pi.write_agent_dir(deps.settings.pi_agent_dir, (deps.prompts_dir / "system.md").read_text())
    ctx = pi.PiContext(
        agent_dir=agent_dir,
        home=deps.settings.work_dir,
        git_config=deps.app_engineer_dir / "gitconfig.pi",
        timeout=deps.settings.pi_timeout,
        runner=deps.pi_run,
    )
    return pi.run(prompt, repo.path, ctx)


@dataclass(frozen=True)
class Change:
    task: str
    branch: str
    title: str
    body: str


def _publish(deps: Deps, repo: Repo, change: Change, dry_run: bool, github: GitHub | None = None) -> Outcome:
    """Shared tail: forbidden paths, runner tests, commit, push (agent/* only), PR + label."""
    task, branch, title, body = change.task, change.branch, change.title, change.body
    changed = repo.changed_files()
    if not changed:
        return Outcome(task, "skipped", "Pi made no changes")
    if bad := repo.forbidden_changes():
        return Outcome(task, "failed", f"forbidden paths changed (no PR): {bad}")
    ok, test_summary = deps.tests(repo.path, changed)
    if not ok:
        return Outcome(task, "failed", f"runner checks failed (no PR):\n{test_summary}")
    full_body = f"{body.strip()}\n\n### Runner checks\n{test_summary}\n\n{FOOTER}\n"
    if dry_run:
        return Outcome(task, "dry-run", f"would push {branch} and open a PR", data={"title": title, "files": changed})
    repo.commit(title)
    repo.push(branch)
    pr = (github or deps.github).open_pr(branch, title, full_body)
    State(deps.settings.work_dir / "state" / "engineer.json").bump(task, et_day(deps.now()))
    return Outcome(task, "opened", f"PR #{pr['number']}", pr_url=pr.get("html_url", ""))


def fix_pr(deps: Deps, dry_run: bool = False) -> Outcome:
    task = "fix-pr"
    if _cap_reached(deps, task):
        return Outcome(task, "skipped", "daily PR cap reached")
    open_prs = deps.github.open_agent_prs()
    if len(open_prs) >= config.MAX_OPEN_AGENT_PRS:
        return Outcome(task, "skipped", f"{len(open_prs)} open agent PRs awaiting review — not opening another")
    for issue in deps.github.open_issues(config.FIX_LABELS):
        labels = {lbl["name"] if isinstance(lbl, dict) else str(lbl) for lbl in issue.get("labels", [])}
        if not set(config.FIX_LABELS) <= labels:
            continue  # defence in depth: the human gate is BOTH labels
        number = int(issue["number"])
        branch = f"agent/fix-{number}-{slug(issue.get('title', ''))}"
        if any(references_issue(pr, number) for pr in open_prs) or deps.github.pulls_for_branch(branch):
            continue  # one PR per issue, ever (a human-closed one is not re-proposed)
        status = _IssueStatus(deps, number, dry_run)
        status.post("started: the engineer agent is working on this issue (branch `" + branch + "`).")
        repo = deps.clone(deps.settings.work_dir / "clones" / f"fix-{number}")
        repo.new_branch(branch)
        prompt = _fill(
            (deps.prompts_dir / "fix-pr.md").read_text(),
            branch=branch,
            number=str(number),
            title=redact(issue.get("title", "")),
            body=redact(issue.get("body") or ""),
        )
        result = _run_pi(deps, repo, prompt)
        if result.timed_out:
            out = Outcome(task, "failed", f"Pi timed out after {deps.settings.pi_timeout}s on #{number} (no PR)")
        elif reason := result.declined:
            out = Outcome(task, "declined", f"#{number}: {reason}")
        else:
            title = f"fix: {issue.get('title', '').strip()[:72]} (#{number})"
            # Refs, not Fixes: merging the agents' own fix must not close (and so confirm) the finding; the
            # owner confirms it after review (spec 0021).
            body = f"{result.final_text}\n\nRefs #{number}"
            out = _publish(deps, repo, Change(task, branch, title, body), dry_run)
        status.post(_status_text(out))
        return out
    return Outcome(task, "skipped", "no agent-fix issues")


class _IssueStatus:
    """Status comments on the handoff issue (no comments in a dry run)."""

    def __init__(self, deps: Deps, number: int, dry_run: bool) -> None:
        self.deps, self.number, self.dry_run = deps, number, dry_run

    def post(self, text: str) -> None:
        if not self.dry_run:
            self.deps.github.comment_issue(self.number, f"**alt-agi engineer** — {redact(text)}")


def _status_text(out: Outcome) -> str:
    """One line per outcome; runner text, with only the first line of any detail (no test logs)."""
    first = (out.detail or "").strip().splitlines()[0] if (out.detail or "").strip() else ""
    if out.status == "opened":
        return f"PR opened: {out.pr_url or first} — it needs human review; the agent never merges."
    if out.status == "declined":
        return f"declined, no PR: {first}"
    if out.status == "skipped":
        return f"no PR: {first}"
    if out.status == "dry-run":
        return f"dry run: {first}"
    return f"failed, no PR: {first}"


# ── skill graduation ──────────────────────────────────────────────────────────


def _ledger(public: Path) -> dict[str, str]:
    """skill name -> latest timestamp of an entry whose actor is ``agent``."""
    latest: dict[str, str] = {}
    path = public / ".curator_ledger.jsonl"
    if not path.is_file():
        return latest
    for line in path.read_text().splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        name = str(entry.get("skill") or entry.get("name") or "")
        if entry.get("actor") == "agent" and name:
            latest[name] = max(latest.get(name, ""), str(entry.get("ts") or entry.get("timestamp") or ""))
    return latest


def graduation_candidates(public: Path) -> list[str]:
    """Agent-authored public-profile skills (not bundled), most recently touched first."""
    if not public.is_dir():
        return []
    manifest = public / ".bundled_manifest"
    bundled = {ln.split(":", 1)[0].strip() for ln in manifest.read_text().splitlines()} if manifest.is_file() else set()
    agent = _ledger(public)
    names = [
        p.parent.name
        for p in public.glob("*/SKILL.md")
        if not p.parent.name.startswith(".") and p.parent.name not in bundled and p.parent.name in agent
    ]
    return sorted(names, key=lambda n: agent[n], reverse=True)


def skill_graduation(deps: Deps, dry_run: bool = False) -> Outcome:
    task = "skill-graduation"
    if _cap_reached(deps, task):
        return Outcome(task, "skipped", "daily PR cap reached")
    if len(deps.github.open_agent_prs()) >= config.MAX_OPEN_AGENT_PRS:
        return Outcome(task, "skipped", "2 open agent PRs awaiting review — not opening another")
    public = deps.settings.public_skills
    for name in graduation_candidates(public):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", name):
            continue
        text = (public / name / "SKILL.md").read_text()
        if PRIVATE_HINTS.search(text):
            continue  # nothing private reaches a public repo
        branch = f"agent/skill-{name}"
        if deps.github.pulls_for_branch(branch):
            continue
        repo = deps.clone(deps.settings.work_dir / "clones" / f"skill-{name}")
        if (repo.path / "skills" / name).exists():
            continue  # already a reviewed skill
        repo.new_branch(branch)
        prompt = _fill(
            (deps.prompts_dir / "skill-graduation.md").read_text(), branch=branch, name=name, text=redact(text)
        )
        result = _run_pi(deps, repo, prompt)
        if result.timed_out:
            return Outcome(task, "failed", f"Pi timed out on {name} (no PR)")
        if reason := result.declined:
            return Outcome(task, "declined", f"{name}: {reason}")
        title = f"feat(skills): graduate agent-authored {name}"
        body = f"{result.final_text}\n\nGraduated from the public trading profile's own skill `{name}`."
        return _publish(deps, repo, Change(task, branch, title, body), dry_run)
    return Outcome(task, "skipped", "no agent-authored public skills to graduate")


# ── Strategy Lab: implement an approved StrategySpec on alt-backend (spec 0017) ─────────────────────────

_SPEC_BLOCK = re.compile(r"```json\s*\n(\{.*?\})\s*\n```", re.S)
_PACKAGE = re.compile(r"^[a-z][a-z0-9_]{2,48}$")
RESERVED_PACKAGES = frozenset({"alt_swing_01", "d2_balanced_trend", "registry"})


def spec_from_issue(issue: dict[str, Any]) -> dict[str, Any] | None:
    """The StrategySpec JSON the alt-backend lab runner put in the handoff issue (first ```json block)."""
    m = _SPEC_BLOCK.search(issue.get("body") or "")
    if not m:
        return None
    try:
        spec = json.loads(m.group(1))
    except ValueError:
        return None
    pkg = spec.get("package") if isinstance(spec, dict) else None
    if spec.get("schema") != "altoguarda.strategy-spec.v1" or not isinstance(pkg, str):
        return None
    return spec if _PACKAGE.fullmatch(pkg) and pkg not in RESERVED_PACKAGES else None


def strategy_paths_problems(changed: list[str], package: str) -> list[str]:
    """Only the strategy's own package and tests; strategy.py and test_vectors.json present (ADR-010 §3)."""
    allowed = (f"app/strategies/{package}/", f"tests/strategies/{package}/")
    problems = [f"{f}: outside {allowed[0]} and {allowed[1]}" for f in changed if not f.startswith(allowed)]
    for need in ("strategy.py", "test_vectors.json", "spec.json"):
        if f"app/strategies/{package}/{need}" not in changed:
            problems.append(f"missing app/strategies/{package}/{need}")
    return problems


def _next_strategy_issue(gh: GitHub) -> tuple[dict[str, Any], dict[str, Any], str] | None:
    open_prs = gh.open_agent_prs()
    if len(open_prs) >= config.MAX_OPEN_STRATEGY_PRS:
        return None
    for issue in gh.open_issues((config.STRATEGY_LABEL,)):
        spec = spec_from_issue(issue)
        if spec is None:
            continue
        branch = f"agent/strategy-{spec['package'].replace('_', '-')}"
        if gh.pulls_for_branch(branch):
            continue  # one PR per spec, ever
        return issue, spec, branch
    return None


def _strategy_change(
    deps: Deps, repo: Repo, issue: dict[str, Any], spec: dict[str, Any], branch: str
) -> Outcome | Change:
    """Pi's edit of one spec checked: an Outcome when there is nothing to publish, else the Change."""
    task, number, package = "implement-strategy", int(issue["number"]), str(spec["package"])
    prompt = _fill(
        (deps.prompts_dir / "implement-strategy.md").read_text(),
        branch=branch,
        number=str(number),
        package=package,
        spec=json.dumps(spec, indent=2, sort_keys=True),
    )
    result = _run_pi(deps, repo, prompt)
    if result.timed_out:
        return Outcome(task, "failed", f"Pi timed out after {deps.settings.pi_timeout}s on #{number} (no PR)")
    if reason := result.declined:
        return Outcome(task, "declined", f"#{number}: {reason}")
    if problems := strategy_paths_problems(repo.changed_files(), package):
        return Outcome(task, "failed", "strategy PR refused (no PR): " + "; ".join(problems[:10]))
    title = f"strategy: {spec.get('strategy_id', package)} {spec.get('version', '')} (#{number})".strip()
    body = (
        f"{result.final_text}\n\nImplements the approved StrategySpec `{spec.get('strategy_id')}` "
        f"(package `{package}`). The strategy PR gate and conformance kit judge it; the lab runner then runs "
        f"the pre-registered trial. Closes #{number}"
    )
    return Change(task, branch, title, body)


def implement_strategy(deps: Deps, dry_run: bool = False) -> Outcome:
    task = "implement-strategy"
    gh = deps.strategy_github
    found = _next_strategy_issue(gh) if gh is not None and not _cap_reached(deps, task) else None
    if gh is None or found is None:
        why = (
            "no strategy repository client configured"
            if gh is None
            else ("no agent-strategy issue to implement, a strategy PR awaits review, or the daily cap is reached")
        )
        return Outcome(task, "skipped", why)
    issue, spec, branch = found
    repo = deps.clone_strategy(deps.settings.work_dir / "clones" / f"strategy-{int(issue['number'])}")
    repo.new_branch(branch)
    change = _strategy_change(deps, repo, issue, spec, branch)
    return change if isinstance(change, Outcome) else _publish(deps, repo, change, dry_run, github=gh)


TASKS: dict[str, Callable[[Deps, bool], Outcome]] = {
    "fix-pr": fix_pr,
    "skill-graduation": skill_graduation,
    "implement-strategy": implement_strategy,
}
