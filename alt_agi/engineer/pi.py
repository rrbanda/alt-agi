"""Run the Pi coding agent headless inside a clone.

``models.json`` is generated from env at start: the provider's ``apiKey`` is the NAME of the env
var (``LLM_API_KEY``), which Pi resolves at request time — no secret is ever written to disk. Pi
runs with a scrubbed environment: no netrc, no credential helper (its git config has none), so it
can edit, build and test but cannot push or call GitHub; the runner does that deterministically.

Flags (Pi 0.73.1, docs/models.md, docs/json.md, README "CLI Reference"):
``-p --mode json --provider altagi --model <id> --no-session --no-extensions --no-skills
--no-prompt-templates --no-themes --tools read,bash,edit,write,grep,find,ls``; env
``PI_CODING_AGENT_DIR`` (models.json + APPEND_SYSTEM.md), ``PI_OFFLINE=1``.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from alt_agi.engineer import config
from alt_agi.engineer.redact import redact

PROVIDER = "altagi"
TIMEOUT_EXIT = 124  # the exit code timeout(1) uses; reported when Pi exceeds its wall-clock limit
API_TYPES = ("openai-completions", "openai-responses")


class LLMConfigError(RuntimeError):
    """Pi's model config cannot be generated from the environment."""


class LLMConfigMissing(LLMConfigError):
    def __init__(self) -> None:
        super().__init__("Pi model config: LLM_BASE_URL and LLM_MODEL are required")


class LLMApiInvalid(LLMConfigError):
    def __init__(self, api: str) -> None:
        super().__init__(f"Pi model config: LLM_API must be one of {API_TYPES}, got {api!r}")


TOOLS = "read,bash,edit,write,grep,find,ls"
PromptRun = Callable[[Sequence[str], Path, dict[str, str], int], tuple[int, str]]


def models_json() -> dict:
    base_url, model = config.env("LLM_BASE_URL"), config.env("LLM_MODEL")
    if not base_url or not model:
        raise LLMConfigMissing
    api = config.env("LLM_API") or "openai-completions"
    if api not in API_TYPES:
        raise LLMApiInvalid(api)
    return {
        "providers": {
            PROVIDER: {
                "baseUrl": base_url,
                "api": api,
                "apiKey": "LLM_API_KEY",  # the env var NAME: Pi resolves it at request time
                "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": False},
                "models": [{"id": model}],
            }
        }
    }


def write_agent_dir(agent_dir: Path, system_rules: str) -> Path:
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / "models.json").write_text(json.dumps(models_json(), indent=2) + "\n")
    (agent_dir / "APPEND_SYSTEM.md").write_text(system_rules)
    return agent_dir


def pi_env(agent_dir: Path, home: Path, pi_git_config: Path) -> dict[str, str]:
    keep = {k: os.environ[k] for k in ("PATH", "LANG", "TZ", "LLM_API_KEY") if k in os.environ}
    keep.update(
        HOME=str(home),
        PI_CODING_AGENT_DIR=str(agent_dir),
        PI_OFFLINE="1",
        PI_SKIP_VERSION_CHECK="1",
        PI_TELEMETRY="0",
        GIT_CONFIG_GLOBAL=str(pi_git_config),  # no credential helper: Pi cannot push
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
    )
    return keep


def argv(prompt: str) -> list[str]:
    return [
        "pi",
        "-p",
        "--mode",
        "json",
        "--provider",
        PROVIDER,
        "--model",
        config.env("LLM_MODEL"),
        "--no-session",
        "--no-extensions",
        "--no-skills",
        "--no-prompt-templates",
        "--no-themes",
        "--tools",
        TOOLS,
        prompt,
    ]


def _default_run(cmd: Sequence[str], cwd: Path, env: dict[str, str], timeout: int) -> tuple[int, str]:
    try:
        proc = subprocess.run(list(cmd), cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        return TIMEOUT_EXIT, (exc.stdout or "") if isinstance(exc.stdout, str) else ""
    return proc.returncode, proc.stdout


@dataclass
class PiResult:
    exit_code: int
    final_text: str
    timed_out: bool

    @property
    def declined(self) -> str | None:
        """Pi's explicit refusal: a final message whose first line starts with ``NO_PR:``."""
        first = self.final_text.strip().splitlines()[0] if self.final_text.strip() else ""
        return first[len("NO_PR:") :].strip() or "no reason given" if first.startswith("NO_PR:") else None


def final_assistant_text(jsonl: str) -> str:
    """The text of the last assistant message in Pi's JSON event stream (``agent_end`` preferred)."""
    text = ""
    for line in jsonl.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        messages = (
            event.get("messages")
            if event.get("type") == "agent_end"
            else (
                [event["message"]]
                if event.get("type") == "message_end" and isinstance(event.get("message"), dict)
                else []
            )
        )
        for msg in messages or []:
            if msg.get("role") != "assistant":
                continue
            parts = msg.get("content") or []
            chunk = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text")
            if chunk.strip():
                text = chunk
    return redact(text)


@dataclass(frozen=True)
class PiContext:
    """Where and how Pi runs: its agent dir (models.json, rules), HOME, git config, time limit."""

    agent_dir: Path
    home: Path
    git_config: Path
    timeout: int
    runner: PromptRun | None = None


def run(prompt: str, cwd: Path, ctx: PiContext) -> PiResult:
    env = pi_env(ctx.agent_dir, ctx.home, ctx.git_config)
    code, out = (ctx.runner or _default_run)(argv(prompt), cwd, env, ctx.timeout)
    return PiResult(code, final_assistant_text(out), code == TIMEOUT_EXIT)
