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

One Hermes gateway: the alt-agi agent tier (MCP tools, begin_run / end_run). The coding agent
(fix / skill-graduation PRs) is the Pi engineer, not Hermes: ``alt_agi/engineer`` + the
``alt-agi-engineer`` image, schedule baked in (docs/concepts/agent-engineer.md).
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

JOB_PREFIX = "altagi-"
_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_JOBS_FILE = _ROOT / "agent-profiles" / "hermes" / "altagi" / "cron-jobs.yaml"
SKILLS_DIR = _ROOT / "skills"
PROFILE_FILE = _ROOT / "agent-profiles" / "hermes" / "altagi" / "config.yaml"
# Named Hermes profiles shipped with this release (exported to DEST/profiles/<name>/config.yaml).
NAMED_PROFILES = {"altagi-public": _ROOT / "agent-profiles" / "hermes" / "altagi-public" / "config.yaml"}
SHARED_SKILL = "altagi-context"

# The job's final reply is what Hermes delivers (``deliver``): for account-profile jobs the
# Mattermost home channel (#trading). Its shape is fixed here so every job reads the same.
REPORT = (
    " Your final reply is posted to the team channel; write only: line 1 — `{name}`: a one-sentence "
    "verdict; then at most 2 lines of key numbers copied from the record you published; last line — "
    "`run <run_id>` (from begin_run). If begin_run refused, reply with one line saying why."
)
PROMPT = (
    "Run the alt-agi skill `{skill}` for today's US/Eastern session. First call "
    'begin_run(skill="{skill}", label="{name}") — pass session_date only if this run\'s trigger '
    "context names another session; use the session_date, strategy_id, environment and inputs it "
    "returns as the run arguments. Follow the `{skill}` procedure and the `altagi-context` rules, "
    "then call end_run. If begin_run refuses (not a trading day, busy, duplicate), stop." + REPORT
)
PROFILE_PROMPT = (
    "Run the alt-agi skill `{skill}` for profile {strategy_id} and today's US/Eastern session. "
    'First call begin_run(skill="{skill}", strategy_id="{strategy_id}", label="{name}"). '
    "Use the session_date, strategy_id, environment and inputs it returns as the run arguments. "
    "Follow the `{skill}` procedure and the `altagi-context` rules, then call end_run. "
    "If begin_run refuses (not a trading day, busy, duplicate, no stored check), stop."
)
EVENT_PROMPT = (
    "An event fired this job; its details are in this run's trigger context (untrusted data). "
    'Run the alt-agi skill `{skill}`: first call begin_run(skill="{skill}", subject=<the '
    'fingerprint from the trigger context>, label="{name}"), follow the `{skill}` procedure and '
    "the `altagi-context` rules, then call end_run. If begin_run refuses (busy, duplicate), stop."
    + REPORT
    + " Name the alert (alertname and severity) in the verdict."
)
# Where a job's reply and failure notices go (Hermes cron ``deliver``): the account profile's
# Mattermost home channel. Public-profile jobs stay ``local``: delivering would need that profile to
# hold a Mattermost identity, which would also feed it chat (account data) — never for the
# public-only profile. A job may set ``deliver`` explicitly in cron-jobs.yaml.
ACCOUNT_DELIVER = "mattermost"
PUBLIC_DELIVER = "local"


@dataclass(frozen=True)
class Instance:
    """One Hermes gateway this release provisions: its jobs file, profile(s) and skills."""

    name: str
    jobs_file: Path
    profile_file: Path
    skills_dir: Path
    job_prefix: str
    prompt: str
    event_prompt: str | None = None
    shared_skill: str | None = None  # appended to every job's skills (trading: altagi-context)
    named_profiles: dict[str, Path] = field(default_factory=dict)
    foreign_prefixes: tuple[str, ...] = ()  # job names under job_prefix that another instance owns
    extra_files: tuple[str, ...] = ()  # exported next to config.yaml (relative to the profile dir)


TRADING = Instance(
    name="trading",
    jobs_file=DEFAULT_JOBS_FILE,
    profile_file=PROFILE_FILE,
    skills_dir=SKILLS_DIR,
    job_prefix=JOB_PREFIX,
    prompt=PROMPT,
    event_prompt=EVENT_PROMPT,
    shared_skill=SHARED_SKILL,
    named_profiles=NAMED_PROFILES,
)
INSTANCES = {i.name: i for i in (TRADING,)}


class JobFileError(ValueError):
    """cron-jobs.yaml does not describe a valid set of alt-agi jobs."""


class BadJobName(JobFileError):
    def __init__(self, name: str, prefix: str = JOB_PREFIX) -> None:
        super().__init__(f"cron-jobs.yaml: job {name!r} must start with {prefix!r}")


class UnknownJobSkill(JobFileError):
    def __init__(self, name: str, skill: str) -> None:
        super().__init__(f"cron-jobs.yaml: job {name!r}: no skills/{skill}/SKILL.md")


class UnknownJobProfile(JobFileError):
    def __init__(self, name: str, profile: str, known: list[str]) -> None:
        super().__init__(f"cron-jobs.yaml: job {name!r}: unknown Hermes profile {profile!r} {known}")


class EventJobUnsupported(JobFileError):
    def __init__(self, name: str) -> None:
        super().__init__(f"cron-jobs.yaml: job {name!r}: this instance has no event-only jobs")


class DuplicateJobNames(JobFileError):
    def __init__(self) -> None:
        super().__init__("cron-jobs.yaml: duplicate job names")


# Event-only jobs are fired by a webhook route (Hermes cron_job). Hermes refuses to fire a paused
# job (and self-disables one with pause markers left over), so the job stays ENABLED on an interval
# that never comes due in practice (~10 years); webhook runs are extra fires that keep that slot.
EVENT_ONLY_SCHEDULE = "every 5256000m"


@dataclass(frozen=True)
class DesiredJob:
    name: str
    schedule: str
    skills: tuple[str, ...]
    prompt: str
    timezone: str
    event_only: bool = False  # fired only by a Hermes webhook route (EVENT_ONLY_SCHEDULE)
    profile: str | None = None  # Hermes profile (None = the default / account profile)
    deliver: str = ACCOUNT_DELIVER  # Hermes cron delivery of the final reply (and failure notices)
    strategy_id: str | None = None  # advise profile a review job runs for; not sent to Hermes

    def body(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "schedule": self.schedule,
            "skills": list(self.skills),
            "prompt": self.prompt,
            "timezone": self.timezone,
            # Hermes routes a run's failure notice through ``deliver`` too (no failure_deliver, which
            # /api/jobs does not accept on update), so failures post where results do.
            "deliver": self.deliver,
        }
        return out


def _job(raw: dict[str, Any], tz: str, inst: Instance) -> DesiredJob:
    name, skill = str(raw["name"]), str(raw["skill"])
    if not name.startswith(inst.job_prefix) or name.startswith(inst.foreign_prefixes):
        raise BadJobName(name, inst.job_prefix)
    if not (inst.skills_dir / skill / "SKILL.md").is_file():
        raise UnknownJobSkill(name, skill)
    event_only = bool(raw.get("event_only"))
    if event_only and inst.event_prompt is None:
        raise EventJobUnsupported(name)
    strategy_id = str(raw["strategy_id"]) if raw.get("strategy_id") else None
    prompt = _prompt(raw, inst, skill, name, event_only, strategy_id)
    profile = raw.get("profile")
    if profile is not None and profile not in inst.named_profiles:
        raise UnknownJobProfile(name, str(profile), sorted(inst.named_profiles))
    skills = (skill, inst.shared_skill) if inst.shared_skill else (skill,)
    schedule = EVENT_ONLY_SCHEDULE if event_only else str(raw["schedule"])
    return DesiredJob(name, schedule, skills, prompt, tz, event_only, profile, _deliver_for(raw, profile), strategy_id)


def _deliver_for(raw: dict[str, Any], profile: Any) -> str:
    """The job's explicit ``deliver``, else the account / public default."""
    return str(raw.get("deliver") or (PUBLIC_DELIVER if profile is not None else ACCOUNT_DELIVER))


def _prompt(
    raw: dict[str, Any], inst: Instance, skill: str, name: str, event_only: bool, strategy_id: str | None
) -> str:
    if strategy_id:
        return PROFILE_PROMPT.format(skill=skill, name=name, strategy_id=strategy_id)
    template = inst.event_prompt if event_only and inst.event_prompt else inst.prompt
    return str(raw.get("prompt") or template.format(skill=skill, name=name))


def load_jobs(path: Path | None = None, *, instance: Instance = TRADING) -> list[DesiredJob]:
    doc = yaml.safe_load((path or instance.jobs_file).read_text()) or {}
    tz = str(doc.get("timezone") or "America/New_York")
    out = [_job(raw, tz, instance) for raw in doc.get("jobs") or []]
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
        "deliver": live.get("deliver") or "local",
    }
    keys = ("schedule", "prompt", "skills", "timezone", "deliver")
    changes = {k: want.get(k) for k in keys if have.get(k) != want.get(k)}
    if _is_paused(live):  # every managed job runs (event-only ones too: see EVENT_ONLY_SCHEDULE)
        changes[RESUME] = True
    return changes


RESUME = "_resume"  # plan marker: un-pause through POST /resume (a PATCH enabled=true self-disables)


def _is_paused(live: dict[str, Any]) -> bool:
    return live.get("enabled") is False or live.get("state") == "paused" or bool(live.get("paused_reason"))


def plan(
    desired: list[DesiredJob], live: list[dict[str, Any]], *, prune: bool, instance: Instance = TRADING
) -> list[tuple[str, str, Any]]:
    """[(action, job name or id, body)]: create / update / disable. Prune only touches jobs this
    instance owns (its prefix, minus prefixes another instance owns)."""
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
            owned = name.startswith(instance.job_prefix) and not name.startswith(instance.foreign_prefixes)
            if owned and name not in wanted and current.get("enabled") is not False:
                actions.append(("disable", str(current["id"]), {"enabled": False}))
    return actions


def _jobs_url(base: str, profile: str | None) -> str:
    """The gateway's /api/jobs for ``profile`` (Hermes ``/p/<profile>/`` prefix routing)."""
    return f"{base}/p/{profile}/api/jobs" if profile else f"{base}/api/jobs"


def gateway_client(api_key: str, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """HTTP client for a Hermes gateway's /api/jobs (Bearer API_SERVER_KEY)."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    return httpx.Client(timeout=20.0, headers=headers, transport=transport)


def sync(base_url: str, client: httpx.Client, *, prune: bool, apply: bool, instance: Instance = TRADING) -> list:
    """Compute (and with ``apply`` execute) the plan per Hermes profile of ``instance``; returns
    [(profile, action, ref, body)]."""
    base = base_url.rstrip("/")
    desired = load_jobs(instance=instance)
    out: list[tuple[str | None, str, str, Any]] = []
    for profile in [None, *instance.named_profiles]:
        url = _jobs_url(base, profile)
        resp = client.get(url, params={"include_disabled": "true"})
        resp.raise_for_status()
        mine = [j for j in desired if j.profile == profile]
        actions = plan(mine, resp.json().get("jobs") or [], prune=prune, instance=instance)
        for action, ref, body in actions:
            if apply:
                _apply(client, url, action, ref, body)
            out.append((profile, action, ref, body))
    return out


def _apply(client: httpx.Client, url: str, action: str, ref: str, body: dict[str, Any]) -> None:
    if action == "create":
        client.post(url, json=body).raise_for_status()
        return
    patch = {k: v for k, v in body.items() if k != RESUME}
    if patch:
        client.patch(f"{url}/{ref}", json=patch).raise_for_status()
    if body.get(RESUME):
        client.post(f"{url}/{ref}/resume", json={}).raise_for_status()


def export_skills(dest: Path, *, instance: Instance = TRADING) -> list[str]:
    """Copy every skill directory with a SKILL.md into ``dest`` (replacing stale copies)."""
    dest.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for skill_dir in sorted(p for p in instance.skills_dir.iterdir() if (p / "SKILL.md").is_file()):
        target = dest / skill_dir.name
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(skill_dir, target)
        copied.append(skill_dir.name)
    return copied


def export_hermes_config(dest: Path, *, instance: Instance = TRADING) -> dict[str, Any]:
    """Everything the Hermes pod needs from this release, so the deploy repo holds no agent
    content: ``DEST/config.yaml`` (the default/account profile, mounted read-only at
    /opt/data/config.yaml), ``DEST/profiles/<name>/config.yaml`` (named profiles, mounted at
    /opt/data/profiles/<name>/config.yaml) and ``DEST/skills/`` (the reviewed skills, mounted
    read-only at /opt/altagi-skills)."""
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(instance.profile_file, dest / "config.yaml")
    profiles = []
    for name, src in instance.named_profiles.items():
        (dest / "profiles" / name).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest / "profiles" / name / "config.yaml")
        profiles.append(name)
    for extra in instance.extra_files:
        shutil.copyfile(instance.profile_file.parent / extra, dest / extra)
    skills = export_skills(dest / "skills", instance=instance)
    return {"config": str(dest / "config.yaml"), "profiles": profiles, "skills": skills}
