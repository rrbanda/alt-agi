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

**Role mode** (``hermes-cron-sync --roles``, spec 0002 — the agent office): every job belongs to a
role of ``agent-profiles/hermes/roles.yaml``, runs in that role's Hermes profile (event-only jobs
stay in the default profile, which alone holds the webhook) and delivers to
``mattermost:${CHANNEL_<ROLE>}``, resolved from this process's environment — an unset placeholder
fails the sync before any write. @coach's single pot-review job is replaced by one
``altagi-pot-<strategy_id>`` job per advisory pot, generated from alt-agi's pots
(``GET /v1/profiles/reviews``) and delivered to the pot's own channel; ``--prune`` deletes the jobs
of deleted pots and disables the single-profile jobs the role profiles took over. Without
``--roles`` the single-profile behaviour is unchanged until the deploy switches.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx
import yaml

from alt_agi.agent_tier import roles as office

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
    template = inst.event_prompt if event_only and inst.event_prompt else inst.prompt
    prompt = str(raw.get("prompt") or template.format(skill=skill, name=name))
    profile = raw.get("profile")
    if profile is not None and profile not in inst.named_profiles:
        raise UnknownJobProfile(name, str(profile), sorted(inst.named_profiles))
    skills = (skill, inst.shared_skill) if inst.shared_skill else (skill,)
    schedule = EVENT_ONLY_SCHEDULE if event_only else str(raw["schedule"])
    return DesiredJob(name, schedule, skills, prompt, tz, event_only, profile, _deliver_for(raw, profile))


def _deliver_for(raw: dict[str, Any], profile: Any) -> str:
    """The job's explicit ``deliver``, else the account / public default."""
    return str(raw.get("deliver") or (PUBLIC_DELIVER if profile is not None else ACCOUNT_DELIVER))


def load_jobs(path: Path | None = None, *, instance: Instance = TRADING) -> list[DesiredJob]:
    doc = yaml.safe_load((path or instance.jobs_file).read_text()) or {}
    tz = str(doc.get("timezone") or "America/New_York")
    out = [_job(raw, tz, instance) for raw in doc.get("jobs") or []]
    if len({j.name for j in out}) != len(out):
        raise DuplicateJobNames
    return out


# ── role mode: jobs by role, per-pot jobs ────────────────────────────────────

POT_JOB_PREFIX = "altagi-pot-"
WORKSPACES = "roles.yaml workspaces"
# A read token for GET /v1/profiles/reviews (the pots and their channel ids) in role mode.
POTS_TOKEN_ENV = "ALT_AGI_CRON_SYNC_TOKEN"
_CHANNEL_ID = re.compile(r"^[A-Za-z0-9]{1,64}$")  # Mattermost ids are 26 alphanumerics
_STRATEGY_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")  # contracts/profile.py STRATEGY_PATTERN
POT_PROMPT = (
    "Advisory pot `{strategy_id}`, today's US/Eastern session. Call get_pot_reviews() and use only the "
    "pot whose strategy_id is `{strategy_id}`; act only on what it says is due for that pot. If "
    '`{strategy_id}` is in `due`: begin_run(skill="profile-review", subject="{strategy_id}", '
    'label="{name}"), follow the `profile-review` procedure and the `altagi-context` rules, then end_run. '
    'If `feedback_due` is true: begin_run(skill="profile-feedback", subject="{strategy_id}", '
    'label="{name}"), follow the `profile-feedback` procedure, then end_run. If begin_run refuses (no '
    "stored check, duplicate, busy), skip that step. Your final reply is posted to this pot's own "
    "channel; write only: if `heartbeat_due` is true, first one line from this pot's days in "
    "get_pot_reviews(window_days=5) — `week: <checks> checks, <clean> clean, <breach> breaches, "
    "<reviews> reviews` — and, if `{strategy_id}` is in `reconfirm`, one line — `rules last confirmed "
    '<rules_confirmed_on or never> — still as written? Reply "still good" or tell me what changed`; '
    "then for each run you finished: a one-sentence verdict, at most 2 lines of key numbers copied from "
    "the record you published, and `run <run_id>`. If you published nothing and `heartbeat_due` is "
    "false, reply exactly [SILENT]."
)


class UnresolvedPlaceholder(JobFileError):
    def __init__(self, what: str, names: list[str]) -> None:
        super().__init__(f"{what}: unresolved placeholder(s) {names} — set them in the environment (alt-infra)")


class BadChannelId(JobFileError):
    def __init__(self, what: str, value: str) -> None:
        super().__init__(f"{what}: {value!r} is not a Mattermost channel id")


class BadPot(JobFileError):
    def __init__(self, strategy_id: str) -> None:
        super().__init__(f"pots: invalid strategy_id {strategy_id!r}")


class NoPotsToken(JobFileError):
    def __init__(self) -> None:
        super().__init__(f"role mode needs {POTS_TOKEN_ENV} (a read token for GET /v1/profiles/reviews)")


@dataclass(frozen=True)
class Pot:
    """An advisory pot as the per-pot jobs need it: the narrow interface to alt-agi's pots.
    ``channel_id`` is the pot's own Mattermost channel (recorded by the deploy, spec 0004)."""

    strategy_id: str
    channel_id: str | None = None

    @property
    def job_name(self) -> str:
        return POT_JOB_PREFIX + re.sub(r"[^a-z0-9-]+", "-", self.strategy_id.lower()).strip("-")


def pots_from_reviews(doc: Mapping[str, Any]) -> list[Pot]:
    """The pots of a ``GET /v1/profiles/reviews`` body (``pots[].strategy_id`` / ``channel_id``)."""
    out = []
    for raw in doc.get("pots") or []:
        sid = str(raw.get("strategy_id") or "")
        if not _STRATEGY_ID.match(sid):
            raise BadPot(sid)
        channel = raw.get("channel_id")
        out.append(Pot(sid, str(channel) if channel else None))
    return out


def fetch_pots(api_url: str, client: httpx.Client, token: str | None = None) -> list[Pot]:
    """alt-agi's advisory pots. Fails loudly: a sync must never mistake "unreachable" for "no pots"
    (``--prune`` would delete every pot's job)."""
    token = token if token is not None else os.environ.get(POTS_TOKEN_ENV, "")
    if not token:
        raise NoPotsToken
    resp = client.get(
        f"{api_url.rstrip('/')}/v1/profiles/reviews",
        params={"window_days": 1},
        headers={"Authorization": f"Bearer {token}"},
    )
    resp.raise_for_status()
    return pots_from_reviews(resp.json())


def _channel(channel_id: str, what: str) -> str:
    if not _CHANNEL_ID.match(channel_id):
        raise BadChannelId(what, channel_id)
    return f"mattermost:{channel_id}"


def workspace_deliver(role: office.OfficeRole, env: Mapping[str, str]) -> str:
    """``mattermost:<channel id>`` of the role's workspace placeholder."""
    value = env.get(role.workspace_env, "")
    what = "role " + role.name
    if not value:
        raise UnresolvedPlaceholder(what, [role.workspace])
    return _channel(value, what)


def role_jobs(
    roles: dict[str, office.OfficeRole], desired: list[DesiredJob], env: Mapping[str, str]
) -> list[DesiredJob]:
    """The job file in role mode: each job in its role's profile (event-only ones in the default
    profile), delivered to the role's workspace. Jobs a role's pot_jobs replace are dropped."""
    replaced = {r.pot_jobs.replaces for r in roles.values() if r.pot_jobs and r.pot_jobs.replaces}
    owned = [(job, office.role_of_job(roles, job.name)) for job in desired if job.name not in replaced]
    missing = sorted({role.workspace for _, role in owned if not env.get(role.workspace_env)})
    if missing:
        raise UnresolvedPlaceholder(WORKSPACES, missing)
    return [
        replace(job, profile=None if job.event_only else role.name, deliver=workspace_deliver(role, env))
        for job, role in owned
    ]


def _at(time: str, offset_minutes: int, days: str) -> str:
    hour, minute = (int(x) for x in time.split(":"))
    total = hour * 60 + minute + offset_minutes
    return f"{total % 60} {total // 60 % 24} * * {days}"


def pot_jobs(
    coach: office.OfficeRole, pots: list[Pot], *, tz: str = "America/New_York", instance: Instance = TRADING
) -> tuple[list[DesiredJob], list[Pot]]:
    """One job per pot with a channel, staggered (alt-agi keeps one active run); returns (jobs,
    pots skipped because the deploy has not recorded their channel yet)."""
    spec = coach.pot_jobs
    if spec is None:
        return [], []
    skills = (*spec.skills, instance.shared_skill) if instance.shared_skill else spec.skills
    jobs: list[DesiredJob] = []
    skipped: list[Pot] = []
    ordered = sorted(pots, key=lambda p: p.strategy_id)
    for pot in ordered:
        if not pot.channel_id:
            skipped.append(pot)
            continue
        name = pot.job_name
        prompt = POT_PROMPT.format(strategy_id=pot.strategy_id, name=name)
        schedule = _at(spec.time, len(jobs) * spec.stagger_minutes, spec.days)
        deliver = _channel(pot.channel_id, f"pot {pot.strategy_id}")
        jobs.append(DesiredJob(name, schedule, tuple(skills), prompt, tz, False, coach.name, deliver))
    file_jobs = {j.name for j in load_jobs(instance=instance)}
    if len({j.name for j in jobs}) != len(jobs) or file_jobs & {j.name for j in jobs}:
        raise DuplicateJobNames
    return jobs, skipped


@dataclass(frozen=True)
class RolePlan:
    """Desired state for one sync: jobs by Hermes profile, the profiles to visit, and (role mode)
    pots without a channel yet."""

    jobs: list[DesiredJob]
    skipped: list[Pot]
    profiles: list[str | None]
    instance: Instance = TRADING


def role_plan(pots: list[Pot], env: Mapping[str, str] | None = None, *, instance: Instance = TRADING) -> RolePlan:
    """Resolve the whole role-mode state before any write (unresolved placeholders raise here)."""
    env = os.environ if env is None else env
    desired = load_jobs(instance=instance)
    roles = office.load_roles(jobs=[j.name for j in desired])
    jobs = role_jobs(roles, desired, env)
    coach = next((r for r in roles.values() if r.pot_jobs), None)
    tz = desired[0].timezone if desired else "America/New_York"
    extra, skipped = pot_jobs(coach, pots, tz=tz, instance=instance) if coach else ([], [])
    # the single-profile named profiles are visited too, so --prune disables what moved out of them
    profiles: list[str | None] = [None, *roles, *instance.named_profiles]
    return RolePlan(jobs + extra, skipped, profiles, instance)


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
    desired: list[DesiredJob],
    live: list[dict[str, Any]],
    *,
    prune: bool,
    instance: Instance = TRADING,
    keep: frozenset[str] = frozenset(),
) -> list[tuple[str, str, Any]]:
    """[(action, job name or id, body)]: create / update / disable / delete. Prune only touches jobs
    this instance owns (its prefix, minus prefixes another instance owns), never one in ``keep``
    (a pot that still exists but has no channel yet); a pot job is deleted, any other disabled."""
    by_name = {str(j.get("name")): j for j in live}
    actions: list[tuple[str, str, Any]] = []
    for job in desired:
        current = by_name.get(job.name)
        if current is None:
            actions.append(("create", job.name, job.body()))
        elif changes := _differs(job, current):
            actions.append(("update", str(current["id"]), changes))
    if prune:
        actions += _prune(by_name, {j.name for j in desired} | set(keep), instance)
    return actions


def _prune(by_name: dict[str, dict[str, Any]], wanted: set[str], instance: Instance) -> list[tuple[str, str, Any]]:
    file_jobs = {j.name for j in load_jobs(instance=instance)} if instance.jobs_file.is_file() else set()
    actions: list[tuple[str, str, Any]] = []
    for name, current in by_name.items():
        owned = name.startswith(instance.job_prefix) and not name.startswith(instance.foreign_prefixes)
        if not owned or name in wanted:
            continue
        if name.startswith(POT_JOB_PREFIX) and name not in file_jobs:  # a deleted pot's job: removed
            actions.append(("delete", str(current["id"]), {}))
        elif current.get("enabled") is not False:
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
    state = RolePlan(load_jobs(instance=instance), [], [None, *instance.named_profiles], instance)
    return _sync(base_url, client, state, prune=prune, apply=apply)


def sync_roles(base_url: str, client: httpx.Client, roles: RolePlan, *, prune: bool, apply: bool) -> list:
    """Role mode: the plan per role profile from :func:`role_plan`; returns [(profile, action, ref,
    body)] plus ("coach", "skip", pot job, reason) for pots whose channel is not recorded yet."""
    out = _sync(base_url, client, roles, prune=prune, apply=apply)
    for pot in roles.skipped:
        out.append(("coach", "skip", pot.job_name, {"reason": "no channel recorded for this pot yet"}))
    return out


def _sync(base_url: str, client: httpx.Client, state: RolePlan, *, prune: bool, apply: bool) -> list:
    base = base_url.rstrip("/")
    keep = frozenset(p.job_name for p in state.skipped)
    out: list[tuple[str | None, str, str, Any]] = []
    for profile in state.profiles:
        url = _jobs_url(base, profile)
        resp = client.get(url, params={"include_disabled": "true"})
        resp.raise_for_status()
        mine = [j for j in state.jobs if j.profile == profile]
        actions = plan(mine, resp.json().get("jobs") or [], prune=prune, instance=state.instance, keep=keep)
        for action, ref, body in actions:
            if apply:
                _apply(client, url, action, ref, body)
            out.append((profile, action, ref, body))
    return out


def _apply(client: httpx.Client, url: str, action: str, ref: str, body: dict[str, Any]) -> None:
    if action == "create":
        client.post(url, json=body).raise_for_status()
        return
    if action == "delete":
        client.delete(f"{url}/{ref}").raise_for_status()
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


def export_hermes_config(
    dest: Path, *, instance: Instance = TRADING, tool_names: list[str] | tuple[str, ...] | None = None
) -> dict[str, Any]:
    """Everything the Hermes pod needs from this release, so the deploy repo holds no agent
    content: ``DEST/config.yaml`` (the default/account profile, mounted read-only at
    /opt/data/config.yaml), ``DEST/profiles/<name>/config.yaml`` (named profiles, mounted at
    /opt/data/profiles/<name>/config.yaml), ``DEST/skills/`` (the reviewed skills, mounted
    read-only at /opt/altagi-skills) and ``DEST/roles/<role>/{config.yaml,SOUL.md}`` (one profile
    per office role, spec 0002, mounted at /opt/data/profiles/<role>/ once the deploy switches).
    ``tool_names`` (the MCP server's TOOL_NAMES, passed by the CLI) checks every role's tools."""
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
    roles = office.export_role_profiles(dest / "roles", tool_names=tool_names)
    return {"config": str(dest / "config.yaml"), "profiles": profiles, "skills": skills, "roles": roles}
