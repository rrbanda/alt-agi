"""git for the runner: fresh clone, ``agent/...`` branch, one commit, push to that branch only."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from alt_agi.engineer import config
from alt_agi.engineer.github import BranchRefused

Run = Callable[[Sequence[str], Path | None, dict[str, str]], str]

# Paths an agent PR must never touch (humans change these): CI, ratchet baselines, frozen migrations,
# secrets / deploy material.
FORBIDDEN_PATHS = (
    re.compile(r"^\.github/"),
    re.compile(r"^quality/"),
    re.compile(r"^alt_agi/storage/migrations/m\d{4}_"),
    re.compile(r"(^|/)\.env"),
    re.compile(r"^contracts/v1/"),
)


def _default_run(argv: Sequence[str], cwd: Path | None, env: dict[str, str]) -> str:
    return subprocess.run(list(argv), cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


def git_env(git_config: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TZ")}
    env.update(GIT_CONFIG_GLOBAL=str(git_config), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    return env


def slug(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (s[:limit].rstrip("-")) or "change"


def check_branch(branch: str) -> None:
    if (
        not branch.startswith(config.BRANCH_PREFIX)
        or ".." in branch
        or not re.fullmatch(r"agent/[a-z0-9][a-z0-9._/-]{0,90}", branch)
    ):
        raise BranchRefused(branch)


class Repo:
    def __init__(self, path: Path, git_config: Path, run: Run | None = None) -> None:
        self.path = path
        self._env = git_env(git_config)
        self._run = run or _default_run

    def git(self, *args: str) -> str:
        return self._run(["git", *args], self.path, self._env)

    @classmethod
    def clone(cls, dest: Path, git_config: Path, run: Run | None = None, url: str = config.CLONE_URL) -> Repo:
        runner = run or _default_run
        if dest.exists():
            runner(["rm", "-rf", str(dest)], None, git_env(git_config))
        dest.parent.mkdir(parents=True, exist_ok=True)
        runner(["git", "clone", "--depth", "50", url, str(dest)], None, git_env(git_config))
        return cls(dest, git_config, runner)

    def new_branch(self, branch: str) -> None:
        check_branch(branch)
        self.git("checkout", "-b", branch)

    def changed_files(self) -> list[str]:
        """Every path the change touches: both sides of a rename (a moved file is also a removed one)."""
        out = self.git("status", "--porcelain", "--untracked-files=all")
        return sorted({p.strip() for line in out.splitlines() if line.strip() for p in line[3:].split(" -> ")})

    def forbidden_changes(self) -> list[str]:
        return [f for f in self.changed_files() if any(p.search(f) for p in FORBIDDEN_PATHS)]

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git(
            "-c",
            "user.name=alt-agi engineer agent (Pi)",
            "-c",
            "user.email=engineer-agent@altoguarda.invalid",
            "commit",
            "-m",
            message,
        )

    def push(self, branch: str) -> None:
        check_branch(branch)
        self.git("push", "origin", f"HEAD:refs/heads/{branch}")
