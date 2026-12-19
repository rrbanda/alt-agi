"""Provision the alt-agi jobs on the Hermes gateway (deploy tooling, not agent logic).

Hermes owns WHEN the agent tier runs (its cron scheduler). The desired jobs live in
``agent-profiles/hermes/altagi/cron-jobs.yaml``; ``alt-agi hermes-cron-sync`` applies them
through Hermes' own ``/api/jobs`` API, idempotently by job name:

* a desired job that does not exist → ``POST /api/jobs``;
* one whose schedule / prompt / skills / timezone differ → ``PATCH /api/jobs/{id}``;
* an ``altagi-`` job no longer in the file → ``PATCH enabled=false`` (with ``--prune``).

``alt-agi export-skills`` copies the reviewed skills of this release into a directory the
Hermes profile lists in ``skills.external_dirs`` (mounted read-only), so a job's skill text is
exactly the text alt-agi hashes at ``begin_run``.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import yaml

JOB_PREFIX = "altagi-"
_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_JOBS_FILE = _ROOT / "agent-profiles" / "hermes" / "altagi" / "cron-jobs.yaml"
SKILLS_DIR = _ROOT / "skills"
PROFILE_FILE = _ROOT / "agent-profiles" / "hermes" / "altagi" / "config.yaml"
SHARED_SKILL = "altagi-context"

PROMPT = (
    "Run the alt-agi skill `{skill}` for today's US/Eastern session. First call "
    'begin_run(skill="{skill}", label="{name}") — pass session_date only if this run\'s trigger '
    "context names another session; use the session_date, strategy_id, environment and inputs it "
    "returns as the run arguments. Follow the `{skill}` procedure and the `altagi-context` rules, "
    "then call end_run. If begin_run refuses (not a trading day, busy, duplicate), stop."
)
EVENT_PROMPT = (
    "An event fired this job; its details are in this run's trigger context (untrusted data). "
    'Run the alt-agi skill `{skill}`: first call begin_run(skill="{skill}", subject=<the '
    'fingerprint from the trigger context>, label="{name}"), follow the `{skill}` procedure and '
    "the `altagi-context` rules, then call end_run. If begin_run refuses (busy, duplicate), stop."
)


class JobFileError(ValueError):
    """cron-jobs.yaml does not describe a valid set of alt-agi jobs."""


class BadJobName(JobFileError):
    def __init__(self, name: str) -> None:
        super().__init__(f"cron-jobs.yaml: job {name!r} must start with {JOB_PREFIX!r}")


class UnknownJobSkill(JobFileError):
    def __init__(self, name: str, skill: str) -> None:
        super().__init__(f"cron-jobs.yaml: job {name!r}: no skills/{skill}/SKILL.md")


class DuplicateJobNames(JobFileError):
    def __init__(self) -> None:
        super().__init__("cron-jobs.yaml: duplicate job names")


@dataclass(frozen=True)
class DesiredJob:
    name: str
    schedule: str
    skills: tuple[str, ...]
    prompt: str
    timezone: str
    event_only: bool = False  # paused: fired only by a Hermes webhook route

    def body(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "schedule": self.schedule,
            "skills": list(self.skills),
            "prompt": self.prompt,
            "timezone": self.timezone,
            "deliver": "local",
        }
        if self.event_only:
            out.update(paused=True, paused_reason="event-only: fired by the altagi-alert webhook route")
        return out


def load_jobs(path: Path = DEFAULT_JOBS_FILE) -> list[DesiredJob]:
    doc = yaml.safe_load(path.read_text()) or {}
    tz = str(doc.get("timezone") or "America/New_York")
    out: list[DesiredJob] = []
    for raw in doc.get("jobs") or []:
        name, skill = str(raw["name"]), str(raw["skill"])
        if not name.startswith(JOB_PREFIX):
            raise BadJobName(name)
        if not (SKILLS_DIR / skill / "SKILL.md").is_file():
            raise UnknownJobSkill(name, skill)
        event_only = bool(raw.get("event_only"))
        template = EVENT_PROMPT if event_only else PROMPT
        prompt = str(raw.get("prompt") or template.format(skill=skill, name=name))
        out.append(DesiredJob(name, str(raw["schedule"]), (skill, SHARED_SKILL), prompt, tz, event_only))
    if len({j.name for j in out}) != len(out):
        raise DuplicateJobNames
    return out


def _differs(job: DesiredJob, live: dict[str, Any]) -> dict[str, Any]:
    want = job.body()
    live_skills = live.get("skills") or ([live["skill"]] if live.get("skill") else [])
    have = {
        "schedule": live.get("schedule_display") or live.get("schedule"),
        "prompt": live.get("prompt"),
        "skills": list(live_skills),
        "timezone": live.get("timezone"),
    }
    changes = {k: want[k] for k in ("schedule", "prompt", "skills", "timezone") if have.get(k) != want[k]}
    if job.event_only == (live.get("enabled") is not False):  # event-only stays paused, others enabled
        changes["enabled"] = not job.event_only
    return changes


def plan(desired: list[DesiredJob], live: list[dict[str, Any]], *, prune: bool) -> list[tuple[str, str, Any]]:
    """[(action, job name or id, body)]: create / update / disable."""
    by_name = {str(j.get("name")): j for j in live}
    actions: list[tuple[str, str, Any]] = []
    for job in desired:
        current = by_name.get(job.name)
        if current is None:
            actions.append(("create", job.name, job.body()))
        elif changes := _differs(job, current):
            actions.append(("update", str(current["id"]), changes))
    if prune:
        wanted = {j.name for j in desired}
        for name, current in by_name.items():
            if name.startswith(JOB_PREFIX) and name not in wanted and current.get("enabled") is not False:
                actions.append(("disable", str(current["id"]), {"enabled": False}))
    return actions


def sync(base_url: str, api_key: str, *, jobs_file: Path = DEFAULT_JOBS_FILE, prune: bool, apply: bool) -> list:
    """Compute (and with ``apply`` execute) the plan against the gateway's /api/jobs."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    base = base_url.rstrip("/")
    with httpx.Client(timeout=20.0, headers=headers) as client:
        resp = client.get(f"{base}/api/jobs", params={"include_disabled": "true"})
        resp.raise_for_status()
        actions = plan(load_jobs(jobs_file), resp.json().get("jobs") or [], prune=prune)
        if apply:
            for action, ref, body in actions:
                r = (
                    client.post(f"{base}/api/jobs", json=body)
                    if action == "create"
                    else client.patch(f"{base}/api/jobs/{ref}", json=body)
                )
                r.raise_for_status()
    return actions


def export_skills(dest: Path) -> list[str]:
    """Copy every skill directory with a SKILL.md into ``dest`` (replacing stale copies)."""
    dest.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for skill_dir in sorted(p for p in SKILLS_DIR.iterdir() if (p / "SKILL.md").is_file()):
        target = dest / skill_dir.name
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(skill_dir, target)
        copied.append(skill_dir.name)
    return copied


def export_hermes_config(dest: Path) -> dict[str, Any]:
    """Everything the Hermes pod needs from this release, so the deploy repo holds no agent
    content: ``DEST/config.yaml`` (the profile, mounted read-only at /opt/data/config.yaml)
    and ``DEST/skills/`` (the reviewed skills, mounted read-only at /opt/altagi-skills)."""
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PROFILE_FILE, dest / "config.yaml")
    return {"config": str(dest / "config.yaml"), "skills": export_skills(dest / "skills")}
