"""Engineer configuration from the environment — the single source for the image's deploy contract
(scripts/gen_engineer_contract.py reads ENV_SPEC, MOUNTS and ENTRYPOINTS)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_REPO = "rrbanda/alt-agi"


def _repo(value: str) -> str:
    """owner/name of the repository the engineer works on (each install's own alt-agi or fork)."""
    if not re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}", value):
        msg = f"ENGINEER_REPO must be owner/name, got {value!r}"
        raise ValueError(msg)
    return value


REPO = _repo(os.environ.get("ENGINEER_REPO", DEFAULT_REPO))
CLONE_URL = f"https://github.com/{REPO}.git"
# Strategy Lab (spec 0017): the alt-backend repository the implement-strategy task writes strategies into
# (one package under app/strategies/<package>/ per approved spec, handed over as an agent-strategy issue).
DEFAULT_STRATEGY_REPO = "rrbanda/alt-backend"
STRATEGY_REPO = _repo(os.environ.get("ENGINEER_STRATEGY_REPO", DEFAULT_STRATEGY_REPO))
STRATEGY_CLONE_URL = f"https://github.com/{STRATEGY_REPO}.git"
STRATEGY_LABEL = "agent-strategy"
MAX_OPEN_STRATEGY_PRS = 1
API = "https://api.github.com"
BRANCH_PREFIX = "agent/"
PR_LABEL = "agent-pr"
FIX_LABELS = ("agent-finding", "agent-fix")
MAX_OPEN_AGENT_PRS = 2

# name -> (default or None, secret, description). Secrets never carry a default.
ENV_SPEC: dict[str, tuple[str | None, bool, str]] = {
    "ENGINEER_REPO": (DEFAULT_REPO, False, "owner/name of this install's alt-agi repository (its own fork)"),
    "ENGINEER_STRATEGY_REPO": (
        DEFAULT_STRATEGY_REPO,
        False,
        "owner/name of the alt-backend repository implement-strategy opens strategy PRs on (spec 0017)",
    ),
    "LLM_BASE_URL": (None, False, "OpenAI-compatible endpoint for Pi (written into models.json)"),
    "LLM_MODEL": (None, False, "model id served by LLM_BASE_URL"),
    "LLM_API_KEY": (None, True, "API key; models.json references the variable NAME, never the value"),
    "LLM_API": ("openai-completions", False, "Pi api type: openai-completions | openai-responses"),
    "ENGINEER_WORK_DIR": ("/work", False, "work volume: clones, Pi agent dir, state"),
    "ENGINEER_PAUSED": ("0", False, "1 = the scheduler runs nothing (also: file $ENGINEER_WORK_DIR/PAUSED)"),
    "ENGINEER_DAILY_PR_CAP": ("1", False, "max PRs per task per ET day"),
    "ENGINEER_PI_TIMEOUT_SECONDS": ("1800", False, "wall-clock limit for one Pi run"),
    "GH_NETRC": ("/opt/engineer-secrets/netrc", False, "netrc with the 1-hour GitHub App token (mint sidecar)"),
    "GIT_CONFIG_GLOBAL": ("/app/engineer/gitconfig", False, "git config with the credential store helper"),
    "ENGINEER_APP_DIR": ("/app", False, "where engineer/ (prompts, schedule, git configs) lives in the image"),
    "ENGINEER_APP_KEY_DIR": ("/opt/app-key", False, "mint containers: GitHub App app-id, installation-id, private-key"),
    "ENGINEER_SECRETS_DIR": ("/opt/engineer-secrets", False, "mint containers write git-credentials + netrc here"),
    "PI_SKIP_VERSION_CHECK": ("1", False, "Pi: no update check"),
    "PI_TELEMETRY": ("0", False, "Pi: no install telemetry"),
}

# path -> (mode, written by, description)
MOUNTS: dict[str, tuple[str, str, str]] = {
    "/work": ("rw", "volume", "clones, Pi agent dir (models.json, APPEND_SYSTEM.md), state; HOME"),
    "/opt/engineer-secrets": ("ro (agent) / rw (mint)", "mint containers", "git-credentials + netrc, 1-hour App token"),
    "/opt/app-key": ("ro, mint containers only", "secret", "GitHub App app-id, installation-id, private-key"),
    "/opt/graduation/public-skills": ("ro", "trading hermes-data subPath", "public profile skills (graduation)"),
}

ENTRYPOINTS: dict[str, str] = {
    "scheduler": "default: run the tasks on engineer/schedule.toml (ET), honouring the pause switch",
    "run fix-pr|skill-graduation|implement-strategy [--dry-run]": "one task now",
    "mint-once": "mint one App installation token into /opt/engineer-secrets (init container)",
    "mint-loop": "re-mint every 30 min (sidecar)",
    "models-json": "write $ENGINEER_WORK_DIR/.pi/agent/models.json from env (no secrets) and exit",
}

APP_DIR = Path(os.environ.get("ENGINEER_APP_DIR", "/app"))


def env(name: str) -> str:
    default, _secret, _desc = ENV_SPEC[name]
    return os.environ.get(name, default or "")


@dataclass(frozen=True)
class Settings:
    work_dir: Path
    netrc: Path
    git_config: Path
    daily_cap: int
    pi_timeout: int
    paused_env: bool
    public_skills: Path = Path("/opt/graduation/public-skills")

    @property
    def paused(self) -> bool:
        return self.paused_env or (self.work_dir / "PAUSED").exists()

    @property
    def pi_agent_dir(self) -> Path:
        return self.work_dir / ".pi" / "agent"


def load() -> Settings:
    return Settings(
        work_dir=Path(env("ENGINEER_WORK_DIR")),
        netrc=Path(env("GH_NETRC")),
        git_config=Path(env("GIT_CONFIG_GLOBAL")),
        daily_cap=int(env("ENGINEER_DAILY_PR_CAP") or 1),
        pi_timeout=int(env("ENGINEER_PI_TIMEOUT_SECONDS") or 1800),
        paused_env=env("ENGINEER_PAUSED") in ("1", "true", "yes"),
    )
