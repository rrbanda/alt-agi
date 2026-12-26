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
(``GET /v1/profiles/reviews``) and delivered to the pot's own channel, each with a retry job later
that evening (alt-agi keeps one active run); ``--prune`` disables the jobs of deleted pots and the
single-profile jobs the role profiles took over (never deletes: a bad sync is undone by the next). Without
``--roles`` the single-profile behaviour is unchanged until the deploy switches.

**Office jobs** (spec 0007):

* @chief's jobs (``altagi-chief-brief``, ``altagi-chief-wrap``, ``altagi-staff-review``) carry their own
  prompt with ``begin_run(skill=..., subject=...)``. They run in role mode only: a sync without
  ``--roles`` leaves them out, because the default profile's ``hermes`` token cannot begin an office
  skill (alt-agi refuses it to anyone but a chief principal).
* @coach's pre-open jobs: one ``altagi-preopen-<slug>-<hash>`` job (+ ``-retry``) per pot with a
  recorded channel whose template cadence has a pre-open check (``pots[].cadence.pre_open`` — never the
  calendar-dependent ``due_by_cadence``, so a weekend sync plans the same jobs). The retries are minutes
  after the pot's slot (one ``M1,M2 H`` expression); fires at or after the absolute deadline are dropped,
  and a pot whose first fire would already be there is skipped and reported. ``--prune`` keeps the
  pre-open jobs of a skipped pot.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from collections.abc import Callable, Mapping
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
    "`run <run_id>` (from begin_run)."
)
# A clock job with nothing to publish must not speak. Hermes delivers the final reply, and it
# suppresses a reply that is exactly [SILENT]. A holiday, a duplicate, and a busy slot are not news;
# the office brief is where a missed job is reported.
QUIET_REFUSAL = " If begin_run refused (not a trading day, busy, duplicate), reply exactly [SILENT]."
# An alert that could not be investigated is news: the channel should see why, not silence.
SAID_REFUSAL = " If begin_run refused, reply with one line saying why."
PROMPT = (
    "Run the alt-agi skill `{skill}` for today's US/Eastern session. First call "
    'begin_run(skill="{skill}", label="{name}") — pass session_date only if this run\'s trigger '
    "context names another session; use the session_date, strategy_id, environment and inputs it "
    "returns as the run arguments. Follow the `{skill}` procedure and the `altagi-context` rules, "
    "then call end_run. If begin_run refuses (not a trading day, busy, duplicate), stop."
    + REPORT
    + QUIET_REFUSAL
)
EVENT_PROMPT = (
    "An event fired this job; its details are in this run's trigger context (untrusted data). "
    'Run the alt-agi skill `{skill}`: first call begin_run(skill="{skill}", subject=<the '
    'fingerprint from the trigger context>, label="{name}"), follow the `{skill}` procedure and '
    "the `altagi-context` rules, then call end_run. If begin_run refuses (busy, duplicate), stop."
    + REPORT
    + SAID_REFUSAL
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
PRE_OPEN_JOB_PREFIX = "altagi-preopen-"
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
# The retry fires of a pot (``<job>-retry``, later the same evening): alt-agi keeps one active run, so
# a pot's begin_run may have been refused `busy`; a retry redoes only what is still due (a finished
# review leaves `due`, a finished feedback is refused `duplicate`) and stays silent otherwise.
POT_RETRY_PROMPT = (
    "Retry for advisory pot `{strategy_id}`, today's US/Eastern session (an earlier attempt may have "
    "found alt-agi busy). Call get_pot_reviews() and use only the pot whose strategy_id is "
    '`{strategy_id}`. If `{strategy_id}` is in `due`: begin_run(skill="profile-review", '
    'subject="{strategy_id}", label="{name}"), follow the `profile-review` procedure and the '
    "`altagi-context` rules, then end_run. If `feedback_due` is true: "
    'begin_run(skill="profile-feedback", subject="{strategy_id}", label="{name}"), follow the '
    "`profile-feedback` procedure, then end_run. If begin_run refuses (duplicate = already done, busy, "
    "no stored check), skip that step. Your final reply is posted to this pot's own channel; never "
    "repeat the weekly or re-confirmation lines. For each run that published a record: a one-sentence "
    "verdict, at most 2 lines of key numbers copied from the record you published, and `run <run_id>`. "
    "If you published nothing (a run that ended with report_no_op published nothing), reply exactly "
    "[SILENT]."
)
# The pre-open voice of a pot whose cadence has a pre-open check (spec 0007): a run only when the
# session's pre-open check is not clean; a clean check is a justified no-op and the reply stays silent.
_PRE_OPEN_STEPS = (
    'begin_run(skill="pot-preopen", subject="{strategy_id}", label="{name}"); if begin_run refuses (no '
    "stored pre-open check yet, duplicate = already done, busy, not a trading day), reply exactly [SILENT] "
    "and stop. Follow the `pot-preopen` procedure and the `altagi-context` rules, then end_run. Your final "
    "reply is posted to this pot's own channel; write only: a one-sentence verdict, at most 2 lines of key "
    "numbers copied from the record you published, and `run <run_id>`. If you published nothing (a run "
    "that ended with report_no_op published nothing), reply exactly [SILENT]."
)
PRE_OPEN_PROMPT = "Pre-open check of advisory pot `{strategy_id}`, today's US/Eastern session. First call " + (
    _PRE_OPEN_STEPS
)
PRE_OPEN_RETRY_PROMPT = (
    "Retry of the pre-open check of advisory pot `{strategy_id}`, today's US/Eastern session (an earlier "
    "attempt may have found alt-agi busy or the check not yet stored). First call " + _PRE_OPEN_STEPS
)
# The single-profile pot review, kept in role mode for exactly the pots without a job of their own
# (no channel recorded yet): their strategy_ids are listed, never a label.
_KEPT_STEPS = (
    "Call get_pot_reviews() and consider ONLY these pots (they have no job of their own yet): {ids}; "
    "ignore every other pot. One at a time, for each listed strategy_id in `due`: "
    'begin_run(skill="profile-review", subject=<that strategy_id>, label="{name}"), follow the '
    "`profile-review` procedure and the `altagi-context` rules, then end_run. If `feedback_due` is "
    'true, for each listed pot: begin_run(skill="profile-feedback", subject=<its strategy_id>, '
    'label="{name}"), follow the `profile-feedback` procedure, then end_run. If begin_run refuses '
    "(duplicate = already done, busy, no stored check), go to the next. "
)
KEPT_PROMPT = (
    "Quiet daily review of advisory pots for today's US/Eastern session. "
    + _KEPT_STEPS
    + "Your final reply is posted to the team channel; write only: if `heartbeat_due` is true, first "
    "one line from the listed pots' days in get_pot_reviews(window_days=5) — `week: <pots> pots, "
    "<checks> checks, <clean> clean, <breach> breaches, <reviews> reviews` — and for each listed pot in "
    "`reconfirm` one line — `<strategy_id>: rules last confirmed <rules_confirmed_on or never> — still "
    'as written? Reply "still good" or tell me what changed`; then for each run that published a '
    "record: `<strategy_id>`: a one-sentence verdict, at most 2 lines of key numbers copied from the "
    "record you published, and `run <run_id>`. If you published nothing and `heartbeat_due` is false, "
    "reply exactly [SILENT]."
)
KEPT_RETRY_PROMPT = (
    "Retry of the quiet daily pot review for today's US/Eastern session (an earlier attempt may have "
    "found alt-agi busy). "
    + _KEPT_STEPS
    + "Your final reply is posted to the team channel; never repeat the weekly or re-confirmation "
    "lines. For each run that published a record: `<strategy_id>`: a one-sentence verdict, at most 2 "
    "lines of key numbers copied from the record you published, and `run <run_id>`. If you published "
    "nothing (a run that ended with report_no_op published nothing), reply exactly [SILENT]."
)


class UnresolvedPlaceholder(JobFileError):
    def __init__(self, what: str, names: list[str]) -> None:
        super().__init__(f"{what}: unresolved placeholder(s) {names} — set them in the environment (alt-infra)")


class BadChannelId(JobFileError):
    def __init__(self, what: str, value: str) -> None:
        super().__init__(f"{what}: {value!r} is not a Mattermost channel id")


class MalformedPots(JobFileError):
    def __init__(self, problem: str) -> None:
        super().__init__(f"GET /v1/profiles/reviews: {problem} — refusing to plan pot jobs from it")


class PotsUnreadable(JobFileError):
    def __init__(self, url: str, exc: Exception) -> None:
        super().__init__(
            f"cannot read alt-agi's pots from {url} ({type(exc).__name__}: {exc}) — nothing was changed; "
            f"check ALT_AGI_API_URL and {POTS_TOKEN_ENV}"
        )


class NoPotsToken(JobFileError):
    def __init__(self) -> None:
        super().__init__(
            f"role mode needs {POTS_TOKEN_ENV} (a read token with no environments restriction, "
            "for GET /v1/profiles/reviews)"
        )


@dataclass(frozen=True)
class Pot:
    """An advisory pot as the per-pot jobs need it: the narrow interface to alt-agi's pots.
    ``channel_id`` is the pot's own Mattermost channel (recorded by the deploy, spec 0004);
    ``problem`` says why the pot gets no job this sync (skipped and reported, never fatal)."""

    strategy_id: str
    channel_id: str | None = None
    problem: str | None = None
    # the pot's template cadence has a pre-open check (``pots[].cadence.pre_open``; never the
    # calendar-dependent ``due_by_cadence``, false on a weekend sync)
    pre_open: bool = False

    def _suffix(self) -> str:
        slug = re.sub(r"[^a-z0-9-]+", "-", self.strategy_id.lower()).strip("-")[:40].rstrip("-") or "pot"
        digest = hashlib.sha256(self.strategy_id.encode()).hexdigest()[:8]
        return f"{slug}-{digest}"

    @property
    def job_name(self) -> str:
        """``altagi-pot-<slug>-<hash>``: the hash of the exact strategy_id keeps names collision-proof
        (ids differing only in case or ``._:``, or a slug equal to a file job's)."""
        return f"{POT_JOB_PREFIX}{self._suffix()}"

    @property
    def retry_name(self) -> str:
        """The review job's retry job (later the same evening)."""
        return self.job_name + "-retry"

    @property
    def preopen_name(self) -> str:
        """``altagi-preopen-<slug>-<hash>``: the pot's pre-open job, named apart from its review jobs."""
        return f"{PRE_OPEN_JOB_PREFIX}{self._suffix()}"

    @property
    def preopen_retry_name(self) -> str:
        """The pre-open job's retry job (minutes later, before the deadline)."""
        return self.preopen_name + "-retry"


_POTS_KEYS = ("pots", "due", "session_date")
_NOT_AN_OBJECT = f"expected an object with {list(_POTS_KEYS)}"
_NOT_A_LIST = "`pots` is not a list"
_NO_STRATEGY_ID = "a pot entry without strategy_id"


def _pot(raw: Any) -> Pot:
    """One ``pots[]`` entry of GET /v1/profiles/reviews: a pot without a valid id or channel comes back with
    its ``problem`` (skipped this sync); ``cadence.pre_open`` says whether it gets pre-open jobs."""
    if not isinstance(raw, dict) or "strategy_id" not in raw:
        raise MalformedPots(_NO_STRATEGY_ID)
    sid = str(raw.get("strategy_id") or "")
    channel = raw.get("channel_id")
    channel = str(channel) if channel else None
    # the template's cadence (always an object in alt-agi's body): pre-open jobs only when it says so
    pre_open = (raw.get("cadence") or {}).get("pre_open") is True
    problem = None
    if not _STRATEGY_ID.match(sid):
        problem = "invalid strategy_id"
    elif channel is not None and not _CHANNEL_ID.match(channel):
        problem = "invalid channel id"
    elif channel is None:
        problem = "no channel recorded for this pot yet"
    return Pot(sid, channel, problem, pre_open)


def pots_from_reviews(doc: Any) -> list[Pot]:
    """The pots of a ``GET /v1/profiles/reviews`` body (``pots[].strategy_id`` / ``channel_id``).
    The body must be well-formed — a missing key is never read as "no pots" — and a bad pot is
    returned with its ``problem`` (skipped and reported), so it cannot fail every role's sync."""
    if not isinstance(doc, dict) or any(k not in doc for k in _POTS_KEYS):
        raise MalformedPots(_NOT_AN_OBJECT)
    if not isinstance(doc["pots"], list):
        raise MalformedPots(_NOT_A_LIST)
    return [_pot(raw) for raw in doc["pots"]]


def fetch_pots(api_url: str, client: httpx.Client, token: str | None = None) -> list[Pot]:
    """alt-agi's advisory pots. Fails loudly: a sync must never mistake "unreachable" or "malformed"
    for "no pots". The token must have no environments restriction: alt-agi silently leaves out the
    pots of environments a restricted token cannot read (their jobs would then be disabled by
    ``--prune`` until a sync with the right token resumes them)."""
    token = token if token is not None else os.environ.get(POTS_TOKEN_ENV, "")
    if not token:
        raise NoPotsToken
    url = f"{api_url.rstrip('/')}/v1/profiles/reviews"
    try:
        resp = client.get(url, params={"window_days": 1}, headers={"Authorization": f"Bearer {token}"})
        resp.raise_for_status()
        body = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise PotsUnreadable(url, exc) from exc
    return pots_from_reviews(body)


def _channel(channel_id: str, what: str) -> str:
    """``mattermost:<id>`` — Hermes' cron delivery target — of a validated channel id."""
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
    profile), delivered to the role's workspace. Jobs a role's pot_jobs replace are dropped (see
    :func:`kept_pot_review` for the pots that have no job of their own yet)."""
    replaced = {r.pot_jobs.replaces for r in roles.values() if r.pot_jobs and r.pot_jobs.replaces}
    owned = [(job, office.role_of_job(roles, job.name)) for job in desired if job.name not in replaced]
    missing = sorted({role.workspace for _, role in owned if not env.get(role.workspace_env)})
    if missing:
        raise UnresolvedPlaceholder(WORKSPACES, missing)
    return [
        replace(job, profile=None if job.event_only else role.name, deliver=workspace_deliver(role, env))
        for job, role in owned
    ]


_DAY_MINUTES = 24 * 60


def _at(time: str, offsets: list[int], days: str, end: str | None = None) -> str | None:
    """One cron expression firing at ``time`` + each offset (minutes). The fires share the minute (review
    retries are whole hours apart) or the hour (pre-open retries stay in the hour of ``time``) — both
    validated in roles.yaml — so ``M H1,H2`` / ``M1,M2 H`` is exactly them. Fires at or after ``end``
    (HH:MM; default midnight ET) are dropped: past midnight they would land on the next weekday's session
    (and Friday's would never run), past a pre-open deadline they are too late. None when nothing is left."""
    hour, minute = (int(x) for x in time.split(":"))
    limit = _DAY_MINUTES if end is None else int(end[:2]) * 60 + int(end[3:])
    totals = [t for t in (hour * 60 + minute + o for o in offsets) if t < limit]
    if not totals:
        return None
    # one of the two sets is a single value (see above), so the cross product is exactly the fires
    minutes = dict.fromkeys(str(t % 60) for t in totals)
    hours = dict.fromkeys(str(t // 60) for t in totals)
    return f"{','.join(minutes)} {','.join(hours)} * * {days}"


def _checked(pot: Pot) -> Pot:
    """A pot built by hand (tests, callers) validated like one read from alt-agi: a pot that already
    carries a problem keeps it; otherwise its id and channel are checked again."""
    if pot.problem:
        return pot
    return _pot({"strategy_id": pot.strategy_id, "channel_id": pot.channel_id, "cadence": {"pre_open": pot.pre_open}})


@dataclass(frozen=True)
class _Series:
    """One family of per-pot jobs — the review jobs or the pre-open jobs (spec 0007) — as the shared
    stagger loop (:func:`_staggered`) needs it.

    ``names`` gives a pot's (job, retry job) names and ``prompts`` their prompt templates; ``fires`` turns
    minute offsets from the family's slot into one cron expression (None when every fire falls outside
    the family's window: past midnight, or at / after the pre-open deadline). ``stagger`` spaces the pots,
    ``retries`` are the retry job's offsets after a pot's own slot, and ``no_slot`` is the ``problem`` of
    a pot whose first fire is already outside the window (skipped and reported, never silent)."""

    names: Callable[[Pot], tuple[str, str]]
    prompts: tuple[str, str]
    fires: Callable[[list[int]], str | None]
    stagger: int
    retries: tuple[int, ...]
    skills: tuple[str, ...]
    no_slot: str


def _with_shared(skills: tuple[str, ...], instance: Instance) -> tuple[str, ...]:
    """A job's skills plus the instance's shared skill (altagi-context), loaded with every job."""
    return (*skills, instance.shared_skill) if instance.shared_skill else skills


def _staggered(
    coach: office.OfficeRole, pots: list[Pot], series: _Series, tz: str, first_slot: int = 0
) -> tuple[list[DesiredJob], list[Pot]]:
    """Each pot (by strategy_id) its job and retry job, staggered from ``first_slot``; returns (jobs, pots
    without a slot). Delivered to the pot's own channel, in @coach's profile."""
    jobs: list[DesiredJob] = []
    late: list[Pot] = []
    for index, pot in enumerate(sorted(pots, key=lambda p: p.strategy_id)):
        offset = (first_slot + index) * series.stagger
        if series.fires([offset]) is None:
            late.append(replace(pot, problem=series.no_slot))
            continue
        retry = [offset + r for r in series.retries]
        for name, template, offsets in zip(series.names(pot), series.prompts, ([offset], retry), strict=True):
            # a retry job whose every fire is outside the window is simply not created
            if (schedule := series.fires(offsets)) is not None:
                prompt = template.format(strategy_id=pot.strategy_id, name=name)
                deliver = f"mattermost:{pot.channel_id}"
                jobs.append(DesiredJob(name, schedule, series.skills, prompt, tz, False, coach.name, deliver))
    return jobs, late


def pre_open_jobs(
    coach: office.OfficeRole, pots: list[Pot], *, tz: str = "America/New_York", instance: Instance = TRADING
) -> tuple[list[DesiredJob], list[Pot]]:
    """Per pot with a recorded channel whose cadence has a pre-open check (spec 0007): its pre-open job,
    staggered from the slot, and its retry job (minute-level retries); fires at or after the deadline are
    dropped. A pot whose first fire would be at or after the deadline is skipped with a ``problem``.
    Returns (jobs, skipped pots)."""
    spec = coach.pot_jobs.pre_open if coach.pot_jobs else None
    if spec is None:
        return [], []
    series = _Series(
        names=lambda p: (p.preopen_name, p.preopen_retry_name),
        prompts=(PRE_OPEN_PROMPT, PRE_OPEN_RETRY_PROMPT),
        fires=lambda offsets: _at(spec.time, offsets, spec.days, spec.deadline),
        stagger=spec.stagger_minutes,
        retries=spec.retry_after_minutes,
        skills=_with_shared(spec.skills, instance),
        no_slot=f"no pre-open slot before the {spec.deadline} ET deadline (too many pre-open pots for the stagger)",
    )
    # the template's cadence decides, never the calendar: a weekend sync plans the same jobs
    eligible = [p for p in map(_checked, pots) if not p.problem and p.pre_open]
    return _staggered(coach, eligible, series, tz)


def pot_jobs(
    coach: office.OfficeRole,
    pots: list[Pot],
    *,
    tz: str = "America/New_York",
    instance: Instance = TRADING,
    first_slot: int = 0,
) -> tuple[list[DesiredJob], list[Pot]]:
    """Per pot with a channel: its job (staggered from @coach's slot, starting at stagger slot
    ``first_slot``) and its retry job, firing again ``retry_after_minutes`` later — alt-agi keeps one
    active run, so a pot refused `busy` is redone that evening, and a finished one is refused
    `duplicate` / no longer `due`. Returns (jobs, pots skipped with their ``problem``)."""
    spec = coach.pot_jobs
    if spec is None:
        return [], []
    series = _Series(
        names=lambda p: (p.job_name, p.retry_name),
        prompts=(POT_PROMPT, POT_RETRY_PROMPT),
        fires=lambda offsets: _at(spec.time, offsets, spec.days),
        stagger=spec.stagger_minutes,
        retries=spec.retry_after_minutes,
        skills=_with_shared(spec.skills, instance),
        no_slot="no slot before midnight ET (too many pots for the stagger)",
    )
    checked = [_checked(p) for p in pots]
    jobs, late = _staggered(coach, [p for p in checked if not p.problem], series, tz, first_slot)
    return jobs, [p for p in checked if p.problem] + late


@dataclass(frozen=True)
class RolePlan:
    """Desired state for one sync: jobs by Hermes profile, the profiles to visit, and (role mode)
    pots without a channel yet, and pre-open pots without a slot before the pre-open deadline (both
    reported by the sync; ``--prune`` keeps their existing jobs)."""

    jobs: list[DesiredJob]
    skipped: list[Pot]
    profiles: list[str | None]
    instance: Instance = TRADING
    kept: list[str] = field(default_factory=list)  # single-profile jobs kept while some pot has no job
    pre_open_skipped: list[Pot] = field(default_factory=list)  # pre-open pots past the deadline (spec 0007)


def role_plan(pots: list[Pot], env: Mapping[str, str] | None = None, *, instance: Instance = TRADING) -> RolePlan:
    """Resolve the whole role-mode state before any write (unresolved placeholders raise here)."""
    env = os.environ if env is None else env
    desired = load_jobs(instance=instance)
    roles = office.load_roles(jobs=[j.name for j in desired])
    coach = next((r for r in roles.values() if r.pot_jobs), None)
    tz = desired[0].timezone if desired else "America/New_York"
    jobs = role_jobs(roles, desired, env)
    extra, skipped, kept = _pot_side(coach, pots, tz, instance) if coach else ([], [], [])
    pre_open, pre_skipped = pre_open_jobs(coach, pots, tz=tz, instance=instance) if coach else ([], [])
    # the single-profile named profiles are visited too, so --prune disables what moved out of them
    profiles: list[str | None] = [None, *roles, *instance.named_profiles]
    return RolePlan(jobs + extra + pre_open + kept, skipped, profiles, instance, [j.name for j in kept], pre_skipped)


def office_job_names(instance: Instance = TRADING) -> frozenset[str]:
    """The chief role's jobs (spec 0007): they run office skills, which alt-agi lets only a chief principal
    begin — so they exist in role mode only, in @chief's own profile."""
    roles = office.load_roles(jobs=[j.name for j in load_jobs(instance=instance)])
    return frozenset(roles[office.SUBJECT_ROLE].jobs)  # validate() guarantees every role exists


def _pot_side(
    coach: office.OfficeRole, pots: list[Pot], tz: str, instance: Instance
) -> tuple[list[DesiredJob], list[Pot], list[DesiredJob]]:
    """(per-pot jobs, skipped pots, kept jobs). Until every pot has its own job (a channel recorded,
    spec 0004), the single-profile pot review is kept — for exactly the pots without one, at @coach's
    slot with the same retries — and the per-pot jobs start one stagger slot later, never with it."""
    jobs, skipped = pot_jobs(coach, pots, tz=tz, instance=instance)
    if not _waiting(skipped):
        return jobs, skipped, []
    jobs, skipped = pot_jobs(coach, pots, tz=tz, instance=instance, first_slot=1)
    return jobs, skipped, kept_pot_review(coach, _waiting(skipped), tz=tz, instance=instance)


def _waiting(skipped: list[Pot]) -> list[str]:
    """strategy_ids of skipped pots the kept review can still serve (a valid id: never a label)."""
    return sorted({p.strategy_id for p in skipped if _STRATEGY_ID.match(p.strategy_id)})


def kept_pot_review(
    coach: office.OfficeRole, strategy_ids: list[str], *, tz: str = "America/New_York", instance: Instance = TRADING
) -> list[DesiredJob]:
    """The single-profile pot review kept while some pots have no job of its own: same name and
    place (default profile, the account home channel), restricted to those ``strategy_ids``, at
    @coach's slot, plus its retry job (+``retry_after_minutes``, never past midnight)."""
    spec = coach.pot_jobs
    if spec is None or not spec.replaces or not strategy_ids:
        return []
    skills = _with_shared(spec.skills, instance)
    ids = ", ".join(f"`{s}`" for s in strategy_ids)
    out = []
    for name, template, offsets in (
        (spec.replaces, KEPT_PROMPT, [0]),
        (spec.replaces + "-retry", KEPT_RETRY_PROMPT, list(spec.retry_after_minutes)),
    ):
        schedule = _at(spec.time, offsets, spec.days)
        if schedule is not None:
            prompt = template.format(ids=ids, name=name)
            out.append(DesiredJob(name, schedule, skills, prompt, tz, False, None, ACCOUNT_DELIVER))
    return out


def _differs(job: DesiredJob, live: dict[str, Any]) -> dict[str, Any]:
    """The fields of the live job that differ from the desired one (a paused job is also resumed)."""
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
    """[(action, job name or id, body)]: create / update / disable. Prune only touches jobs this
    instance owns (its prefix, minus prefixes another instance owns), never one in ``keep`` (a pot
    that still exists but was skipped this sync). Pruning only disables — a deleted pot's job too —
    so a sync that saw too few pots is undone by the next good one (which resumes the job)."""
    by_name = {str(j.get("name")): j for j in live}
    actions: list[tuple[str, str, Any]] = []
    for job in desired:
        current = by_name.get(job.name)
        if current is None:
            actions.append(("create", job.name, job.body()))
        elif changes := _differs(job, current):
            actions.append(("update", str(current["id"]), changes))
    if prune:
        wanted = {j.name for j in desired} | set(keep)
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
    [(profile, action, ref, body)]. The chief's office jobs are left out: they run only in role mode (the
    default profile's hermes token cannot begin an office skill)."""
    office_jobs = office_job_names(instance)
    jobs = [j for j in load_jobs(instance=instance) if j.name not in office_jobs]
    state = RolePlan(jobs, [], [None, *instance.named_profiles], instance)
    return _sync(base_url, client, state, prune=prune, apply=apply)


def sync_roles(base_url: str, client: httpx.Client, roles: RolePlan, *, prune: bool, apply: bool) -> list:
    """Role mode: the plan per role profile from :func:`role_plan`; returns [(profile, action, ref,
    body)] plus ("coach", "skip", pot job, {"reason": ...}) for each pot skipped this sync."""
    out = _sync(base_url, client, roles, prune=prune, apply=apply)
    for name in roles.kept:
        reason = "kept: some pot has no job of its own yet (no channel recorded, or skipped)"
        out.append((None, "keep", name, {"reason": reason}))
    for pot in roles.skipped:
        reason = pot.problem or "no channel recorded for this pot yet"
        out.append(("coach", "skip", pot.job_name, {"reason": reason, "strategy_id": pot.strategy_id}))
    # pre-open pots without a slot before the deadline (each carries its problem): reported, never silent
    for pot in roles.pre_open_skipped:
        out.append(("coach", "skip", pot.preopen_name, {"reason": pot.problem, "strategy_id": pot.strategy_id}))
    return out


def _sync(base_url: str, client: httpx.Client, state: RolePlan, *, prune: bool, apply: bool) -> list:
    """Read every profile's live jobs and plan everything BEFORE the first write (a profile that
    cannot be read — not mounted, restarting — fails the sync with no write at all), then write
    creates / updates before disables, so the new jobs exist before the old ones stop."""
    base = base_url.rstrip("/")
    keep = frozenset(n for p in state.skipped for n in (p.job_name, p.retry_name))
    # --prune keeps the pre-open jobs of a pot skipped this sync (spec 0007)
    keep |= {n for p in [*state.skipped, *state.pre_open_skipped] for n in (p.preopen_name, p.preopen_retry_name)}
    live: dict[str | None, list[dict[str, Any]]] = {}
    for profile in state.profiles:
        resp = client.get(_jobs_url(base, profile), params={"include_disabled": "true"})
        resp.raise_for_status()
        live[profile] = resp.json().get("jobs") or []
    out: list[tuple[str | None, str, str, Any]] = []
    for profile in state.profiles:
        mine = [j for j in state.jobs if j.profile == profile]
        actions = plan(mine, live[profile], prune=prune, instance=state.instance, keep=keep)
        out += [(profile, action, ref, body) for action, ref, body in actions]
    out.sort(key=lambda a: a[1] == "disable")  # stable: creates / updates first, disables last
    if apply:
        for profile, action, ref, body in out:
            _apply(client, _jobs_url(base, profile), action, ref, body)
    return out


def _apply(client: httpx.Client, url: str, action: str, ref: str, body: dict[str, Any]) -> None:
    """Execute one planned action on the gateway's /api/jobs (create, patch, resume)."""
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
