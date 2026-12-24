"""The agent office's role registry: ``agent-profiles/hermes/roles.yaml`` loaded, validated and
rendered into one Hermes profile per role (spec 0002).

A role (``chief``, ``pm``, ``analyst``, ``coach``, ``product``) is one Hermes profile and one
Mattermost bot: a persona, the skills it owns, the MCP tools its profile exposes (nothing else),
the alt-agi principal behind them, its workspace channel (a ``${CHANNEL_<ROLE>}`` placeholder
resolved by the deploy) and the cron jobs it owns with their deadlines.

Pure: no alt-agi imports beyond the standard library and YAML, so ops tooling, tests and later
services (deliverable deadlines, spec 0003) can read the same registry. Tool names are checked
against the MCP server's ``TOOL_NAMES`` by the caller (``tool_names=``), which keeps this module
below the MCP layer.

Spec 0007 adds two schedule shapes: a schedule entry with ``first_session: true`` is a deliverable owed
only on the month's first trading day (@chief's staff review), and @coach's ``pot_jobs.pre_open`` block
describes the pre-open per-pot jobs — their skill, slot, stagger, minute-level retries and an absolute
deadline in the same hour (the whole-hours retry rule stays for the review ``pot_jobs`` only).

Chat (Hermes' Mattermost platform) has three modes. ``none``: delivery only. ``actions`` (spec 0002;
@pm, @coach): the chat-slot principal's servers — reads plus ``begin_run`` / ``end_run`` (trusted), the
writes held for Hermes' approval prompt (untrusted) and the journal entries (trusted). ``read`` (spec
0011; @chief, @product): the role's own chat reader (ALT_AGI_CHAT_READER_PRINCIPALS) — one trusted
read server with the role's read tools plus ``chat_servers.read``, no run tool, no write, no approvals.
A chat reader never holds a run, so its reads enter no evidence ledger and alt-agi refuses every write.

The chat rules the loader enforces (one ``RoleFileError`` per broken rule):

- chat never uses a cron principal or a cron token env — the chat server would carry the cron token and
  chat reads would enter a cron run's evidence ledger;
- ``actions`` names a chat-slot principal (``office.chat_principals``), ``read`` a chat reader
  (``office.chat_reader_principals``); the two lists never mix;
- a ``read`` role's chat principal and chat token env are its own (one reader per role);
- ``read`` carries no ``approve`` / ``journal``; ``chat_servers.read`` and ``chat_skills`` exist only
  with ``read``, and ``chat_servers.read`` lists reads only — no run, write, chat-only or
  capability-gap tool and nothing ``tools.read`` already lists;
- a read-only role (@chief) may chat ``read``, never ``actions``;
- a role whose cron principal is public-only (``office.public_principals``) never chats: account data
  would reach that profile's public memory;
- ``chat_skills`` are skills a role follows in conversation, never an alt-agi run: owned by one role,
  never a run skill of any role and never in ``AGENT_SKILLS``.

Rendering a ``read`` role: ``mattermost`` = ``[altagi_chat, memory, skills, session_search]``, no
``approvals`` block, the chat token env in the profile env without ``MATTERMOST_APPROVERS``, and a
SOUL.md line on how it answers in chat (plus one per chat skill). The cron servers never change.
"""

from __future__ import annotations

import copy
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

import yaml

_HERMES_DIR = Path(__file__).resolve().parent.parent.parent / "agent-profiles" / "hermes"
ROLES_FILE = _HERMES_DIR / "roles.yaml"
ROLE_NAMES = ("chief", "pm", "analyst", "coach", "product", "quant")
# Chat never uses the role's cron principal: putting the cron read server on Mattermost would record
# chat reads in an active cron run's evidence ledger and break its grounding. `actions` chats through a
# chat-slot principal's servers (writes behind Hermes' approvals); `read` (spec 0011) through the role's
# own chat reader (ALT_AGI_CHAT_READER_PRINCIPALS): one read server, no run, no write.
CHAT_MODES = ("none", "actions", "read")
WORKSPACE = re.compile(r"^\$\{(CHANNEL_[A-Z0-9_]+)\}$")
DEADLINE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
RUN_TOOLS = ("begin_run", "end_run")
# What a read-only role (@chief) may still carry (spec 0009): its own office runs — register, publish its
# skill's advisory output or a justified no-op, end. Never another write tool, chat writes or
# report_capability_gap.
READ_ONLY_RUN_TOOLS = frozenset({*RUN_TOOLS, "report_no_op", "publish_advisory_analysis"})
# The role whose jobs run in alt-agi's office slot: each of its schedule entries names a `subject`.
SUBJECT_ROLE = "chief"
# alt-agi's chat-slot principals (ALT_AGI_AGENT_CHAT_PRINCIPALS default); roles.yaml office.chat_principals
DEFAULT_CHAT_PRINCIPALS: tuple[str, ...] = ("hermes-chat",)
# alt-agi's chat readers (ALT_AGI_CHAT_READER_PRINCIPALS default); roles.yaml office.chat_reader_principals
DEFAULT_CHAT_READER_PRINCIPALS: tuple[str, ...] = ("chief-chat", "product-chat")
# alt-agi's public-only agent principals (ALT_AGI_AGENT_PUBLIC_PRINCIPALS default); office.public_principals.
# A role whose cron principal is one never chats: chat reads account data into that profile's memory.
DEFAULT_PUBLIC_PRINCIPALS: tuple[str, ...] = ("hermes-public",)
# A run's "asked for, cannot do" record (spec 0005): never on a read-only role (spec 0009) nor on a
# chat read server (spec 0011: product records nothing from chat).
CAPABILITY_GAP_TOOL = "report_capability_gap"
# A person's pot changes and journal entries: chat servers only (mirrors mcp_server.CHAT_ONLY_TOOLS,
# checked by tests/unit/test_roles.py).
CHAT_ONLY_TOOLS = frozenset(
    {
        "create_pot",
        "change_profile",
        "change_holdings",
        "change_idea",
        "record_decision",
        "record_note",
        "confirm_rules",
        "undo_change",
        # Strategy Lab (spec 0017): @quant's intake records (journal) and the owner-approved spec
        "lab_save_idea",
        "lab_refine_idea",
        "lab_submit_spec",
    }
)

# MCP server names inside a role profile (the same names as the default profile, so skills and
# delegation (`toolsets=["altagi"]`) read the same everywhere).
READ_SERVER, WRITE_SERVER = "altagi", "altagi_write"
CHAT_READ, CHAT_WRITE, CHAT_JOURNAL = "altagi_chat", "altagi_chat_write", "altagi_chat_journal"
HERMES_TOOLSETS = ("memory", "skills", "session_search")


class RoleFileError(ValueError):
    """roles.yaml does not describe a valid agent office."""


def _fail(problem: str) -> NoReturn:
    raise RoleFileError("roles.yaml: " + problem)


@dataclass(frozen=True)
class Slot:
    """A cron job a role owns and its deliverable deadline (HH:MM US/Eastern; None = event-only).
    ``subject`` (chief entries only, required there): what the job's office run is about — the
    subject its ``begin_run`` passes, so one office skill can run twice a session (spec 0009).
    ``first_session``: the deliverable is owed only on the month's first trading day (staff-review,
    spec 0007), never daily."""

    job: str
    deadline: str | None = None
    subject: str | None = None
    first_session: bool = False


@dataclass(frozen=True)
class ChatServers:
    """The chat principal's servers. ``chat: actions``: reads + run registration (trusted), the
    writes held for Hermes' approval prompt (untrusted) and the trusted journal entries. ``chat: read``
    (spec 0011): one trusted read server under the role's chat reader — the role's read tools plus
    ``read`` (extra read tools for chat only); no run tool, no write."""

    principal: str
    token_env: str
    approve: tuple[str, ...] = ()
    journal: tuple[str, ...] = ()
    read: tuple[str, ...] = ()


_NO_CHAT = ChatServers("", "")  # a role without chat servers (``chat: none``)


@dataclass(frozen=True)
class PreOpenJobs:
    """@coach's pre-open per-pot jobs (spec 0007): one job (+ retry) per pot with a recorded channel
    whose cadence has a pre-open check. ``deadline`` is an absolute HH:MM US/Eastern clock time; fires at
    or after it are dropped. Retries are minutes after the pot's slot (``M1,M2 H``: every fire of one
    pot falls in the hour of ``time``, validated)."""

    skills: tuple[str, ...]
    time: str
    deadline: str
    days: str = "1-5"
    stagger_minutes: int = 3
    retry_after_minutes: tuple[int, ...] = (5, 10)


@dataclass(frozen=True)
class PotJobs:
    """@coach's per-pot jobs: one ``altagi-pot-<strategy_id>`` job per advisory pot, generated from
    alt-agi's pots at sync time (alt_agi/ops/hermes_cron.py); ``pre_open`` adds the pre-open jobs."""

    skills: tuple[str, ...]
    time: str
    days: str = "1-5"
    stagger_minutes: int = 8
    deadline_minutes: int = 30
    replaces: str | None = None  # the single-profile job the per-pot jobs replace in role mode
    # each pot's retry job fires again this many minutes after its slot (whole hours, so one cron
    # expression): a pot refused `busy` by alt-agi's single active run is redone that evening
    retry_after_minutes: tuple[int, ...] = (60, 120)
    pre_open: PreOpenJobs | None = None

    @property
    def all_skills(self) -> tuple[str, ...]:
        """Every skill the per-pot jobs run (the review jobs' and the pre-open jobs')."""
        return (*self.skills, *(self.pre_open.skills if self.pre_open else ()))


@dataclass(frozen=True)
class OfficeRole:
    name: str
    title: str
    channel: str
    persona: str
    principal: str
    token_env: str
    workspace: str
    skills: tuple[str, ...]
    read_tools: tuple[str, ...]
    write_tools: tuple[str, ...]
    chat: str = "none"
    chat_servers: ChatServers | None = None
    also_uses: tuple[str, ...] = ()
    read_only: bool = False
    delegation: bool = False
    mattermost: dict[str, Any] = field(default_factory=dict)
    schedule: tuple[Slot, ...] = ()
    pot_jobs: PotJobs | None = None
    limits: tuple[str, ...] = ()
    handoffs: tuple[str, ...] = ()
    # skills the role follows in conversation (spec 0011; `chat: read` only) — never an alt-agi run
    chat_skills: tuple[str, ...] = ()

    @property
    def workspace_env(self) -> str:
        """The environment variable holding this role's channel id (``CHANNEL_PM``)."""
        match = WORKSPACE.match(self.workspace)
        return match.group(1) if match else ""

    @property
    def jobs(self) -> tuple[str, ...]:
        return tuple(s.job for s in self.schedule)

    @property
    def tools(self) -> frozenset[str]:
        """Every MCP tool any server of this role's profile exposes."""
        chat = self.chat_servers or _NO_CHAT
        return frozenset({*self.read_tools, *self.write_tools, *chat_read_tools(self), *chat.approve, *chat.journal})


# ── loading ──────────────────────────────────────────────────────────────────


def _strs(raw: Any, where: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        _fail(f"{where} must be a list of strings")
    return tuple(raw)


def _slot(raw: Any, role: str) -> Slot:
    if not isinstance(raw, dict) or not raw.get("job"):
        _fail(f"{role}.schedule entries need a `job`")
    deadline = raw.get("deadline")
    if deadline is not None and not DEADLINE.match(str(deadline)):
        _fail(f"{role}.schedule {raw['job']}: deadline {deadline!r} is not HH:MM")
    subject = raw.get("subject")
    if subject is not None and (not isinstance(subject, str) or not subject.strip()):
        _fail(f"{role}.schedule {raw['job']}: subject must be a non-empty string")
    first_session = raw.get("first_session") is True  # owed on the month's first trading day only
    return Slot(str(raw["job"]), None if deadline is None else str(deadline), subject, first_session)


def _chat_servers(raw: Any, role: str) -> ChatServers | None:
    """``chat_servers``: the chat identity (``principal``, ``token_env``) and its tool lists — ``approve``
    and ``journal`` for ``actions``, ``read`` for ``read`` (which list fits which mode is checked later)."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or not raw.get("principal") or not raw.get("token_env"):
        _fail(f"{role}.chat_servers needs principal and token_env")
    return ChatServers(
        principal=str(raw["principal"]),
        token_env=str(raw["token_env"]),
        approve=_strs(raw.get("approve"), f"{role}.chat_servers.approve"),
        journal=_strs(raw.get("journal"), f"{role}.chat_servers.journal"),
        read=_strs(raw.get("read"), f"{role}.chat_servers.read"),
    )


def _pot_jobs(raw: Any, role: str) -> PotJobs | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or not DEADLINE.match(str(raw.get("time", ""))):
        _fail(f"{role}.pot_jobs needs time: HH:MM")
    skills = _strs(raw.get("skills"), f"{role}.pot_jobs.skills")
    if not skills:
        _fail(f"{role}.pot_jobs needs skills")
    retries = tuple(int(x) for x in raw.get("retry_after_minutes", (60, 120)))
    if any(r <= 0 or r % 60 for r in retries):
        _fail(f"{role}.pot_jobs.retry_after_minutes must be whole hours (60, 120, ...)")
    return PotJobs(
        retry_after_minutes=retries,
        skills=skills,
        time=str(raw["time"]),
        days=str(raw.get("days") or "1-5"),
        stagger_minutes=int(raw.get("stagger_minutes", 8)),
        deadline_minutes=int(raw.get("deadline_minutes", 30)),
        replaces=raw.get("replaces"),
        pre_open=_pre_open_jobs(raw.get("pre_open"), role),
    )


def _pre_open_jobs(raw: Any, role: str) -> PreOpenJobs | None:
    """``pot_jobs.pre_open`` (spec 0007): minute-level retries before an absolute deadline. The deadline is
    after ``time`` in the same hour, so every fire of a pot is one ``M1,M2 H`` cron expression."""
    if raw is None:
        return None
    where = f"{role}.pot_jobs.pre_open"
    clock = isinstance(raw, dict) and all(DEADLINE.match(str(raw.get(k, ""))) for k in ("time", "deadline"))
    if not clock:
        _fail(f"{where} needs time and deadline: HH:MM (US/Eastern)")
    time, deadline = str(raw["time"]), str(raw["deadline"])
    if not time < deadline or deadline[:2] != time[:2]:  # zero-padded HH:MM compare as text
        _fail(f"{where}: deadline must be after time, in the same hour")
    retries = tuple(int(x) for x in raw.get("retry_after_minutes", (5, 10)))
    skills = _strs(raw.get("skills"), f"{where}.skills")
    if not skills or any(r <= 0 for r in retries):
        _fail(f"{where} needs skills and positive retry_after_minutes")
    days, stagger = str(raw.get("days") or "1-5"), int(raw.get("stagger_minutes", 3))
    return PreOpenJobs(skills, time, deadline, days, stagger, retries)


_REQUIRED = ("title", "channel", "persona", "principal", "token_env", "workspace")


def _role(name: str, raw: Any) -> OfficeRole:
    if not isinstance(raw, dict):
        _fail(f"role {name!r} must be a mapping")
    missing = [k for k in _REQUIRED if not raw.get(k)]
    if missing:
        _fail(f"role {name!r} lacks {missing}")
    tools = raw.get("tools") or {}
    return OfficeRole(
        name=name,
        title=str(raw["title"]),
        channel=str(raw["channel"]),
        persona=str(raw["persona"]).strip(),
        principal=str(raw["principal"]),
        token_env=str(raw["token_env"]),
        workspace=str(raw["workspace"]),
        skills=_strs(raw.get("skills"), f"{name}.skills"),
        read_tools=_strs(tools.get("read"), f"{name}.tools.read"),
        write_tools=_strs(tools.get("write"), f"{name}.tools.write"),
        chat=str(raw.get("chat") or "none"),
        chat_servers=_chat_servers(raw.get("chat_servers"), name),
        also_uses=_strs(raw.get("also_uses"), f"{name}.also_uses"),
        read_only=bool(raw.get("read_only")),
        delegation=bool(raw.get("delegation")),
        mattermost=dict(raw.get("mattermost") or {}),
        schedule=tuple(_slot(s, name) for s in raw.get("schedule") or []),
        pot_jobs=_pot_jobs(raw.get("pot_jobs"), name),
        limits=_strs(raw.get("limits"), f"{name}.limits"),
        handoffs=_strs(raw.get("handoffs"), f"{name}.handoffs"),
        chat_skills=_strs(raw.get("chat_skills"), f"{name}.chat_skills"),
    )


def load_document(path: Path | None = None) -> dict[str, Any]:
    doc = yaml.safe_load((path or ROLES_FILE).read_text()) or {}
    if not isinstance(doc, dict) or not isinstance(doc.get("roles"), dict):
        _fail("top-level `roles:` mapping missing")
    return doc


def _office_list(office: dict[str, Any], key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """A principal list of roles.yaml ``office:``; absent or empty = alt-agi's default (its settings' mirror)."""
    return _strs(office.get(key), f"office.{key}") or default


def load_roles(
    path: Path | None = None,
    *,
    tool_names: Iterable[str] | None = None,
    skills: Iterable[str] | None = None,
    jobs: Iterable[str] | None = None,
) -> dict[str, OfficeRole]:
    """Load and validate the registry. With ``tool_names`` every tool must exist; with ``skills`` /
    ``jobs`` every one must belong to exactly one role (and no role may own an unknown one)."""
    doc = load_document(path)
    roles = {str(n): _role(str(n), raw) for n, raw in doc["roles"].items()}
    office = doc.get("office") or {}
    validate(
        roles,
        tool_names=tool_names,
        chat_principals=_office_list(office, "chat_principals", DEFAULT_CHAT_PRINCIPALS),
        chat_reader_principals=_office_list(office, "chat_reader_principals", DEFAULT_CHAT_READER_PRINCIPALS),
        public_principals=_office_list(office, "public_principals", DEFAULT_PUBLIC_PRINCIPALS),
    )
    if skills is not None or jobs is not None:
        check_ownership(roles, skills=skills, jobs=jobs)
    return roles


# ── validation ───────────────────────────────────────────────────────────────


def _refuse(where: str, checks: Iterable[tuple[Any, str]]) -> None:
    """Fail on the first check whose value is truthy; a ``{}`` in its problem text shows that value.

    A rule table reads as the rules themselves: each entry is ``(value, problem)``, in the order the
    rules are documented, and the error names the role (``where``) and the first broken rule."""
    for hit, problem in checks:
        if hit:
            _fail(f"{where}: {problem.replace('{}', str(hit))}")


def _check_shape(role: OfficeRole) -> None:
    """One role on its own: a ``${CHANNEL_<ROLE>}`` workspace, a known chat mode with chat servers
    exactly when it chats, a read-only role's limits (its office-run tools only, chat ``read`` at most,
    never ``report_capability_gap``), the ``read``-only chat fields (spec 0011) and chief's subjects."""
    chat, ro, reading = role.chat_servers or _NO_CHAT, role.read_only, role.chat == "read"
    _refuse(f"role {role.name!r}", (
        (not role.workspace_env, "workspace must be a ${CHANNEL_<NAME>} placeholder"),
        (role.chat not in CHAT_MODES, f"chat must be one of {CHAT_MODES}"),
        ((role.chat in ("actions", "read")) != (role.chat_servers is not None),
         "chat_servers is required exactly when chat is `actions` or `read`"),
        (ro and sorted(set(role.write_tools) - READ_ONLY_RUN_TOOLS),
         f"a read-only role carries only {sorted(READ_ONLY_RUN_TOOLS)}, not {{}}"),
        (ro and role.chat == "actions", "a read-only role has no chat writes (chat `read` at most)"),
        (ro and CAPABILITY_GAP_TOOL in role.tools, "a read-only role never carries report_capability_gap"),
        (reading and (chat.approve or chat.journal), "chat `read` has no chat writes (no approve / journal)"),
        (chat.read and not reading, "chat_servers.read is allowed only with chat `read`"),
        (role.chat_skills and not reading, "chat_skills are allowed only with chat `read`"),
    ))  # fmt: skip
    _check_subjects(role)


def _check_subjects(role: OfficeRole) -> None:
    """A subject on chief entries only — required there and unique within the role."""
    where = f"role {role.name!r}"
    if role.name != SUBJECT_ROLE:
        if with_subject := [s.job for s in role.schedule if s.subject is not None]:
            _fail(f"{where}: only {SUBJECT_ROLE} schedule entries carry a subject, not {with_subject}")
        return
    if missing := [s.job for s in role.schedule if not s.subject]:
        _fail(f"{where}: every schedule entry needs a subject (its office run's begin_run subject): {missing}")
    if shared := [x for x, n in Counter(s.subject for s in role.schedule).items() if n > 1]:
        _fail(f"{where}: subjects listed twice {shared}")


def _check_tools(role: OfficeRole, known_tools: frozenset[str] | None) -> None:
    """The role's tool lists: run registration only on write servers, a person's pot changes and journal
    entries only on chat servers, no tool listed twice and, with ``known_tools``, every exposed tool
    (chat servers included) a real MCP tool."""
    where = f"role {role.name!r}"
    if leaked := set(RUN_TOOLS) & set(role.read_tools):
        _fail(f"{where}: {sorted(leaked)} are write-server tools")
    if chat_only := CHAT_ONLY_TOOLS & (set(role.read_tools) | set(role.write_tools)):
        _fail(f"{where}: chat-only tools {sorted(chat_only)} outside the chat servers")
    duplicated = [t for t, n in Counter(role.read_tools + role.write_tools).items() if n > 1]
    if duplicated:
        _fail(f"{where}: tools listed twice {duplicated}")
    if known_tools is not None and (unknown := role.tools - known_tools):
        _fail(f"{where}: unknown MCP tools {sorted(unknown)}")


def _twice(items: Iterable[str]) -> list[str]:
    """The items listed more than once, sorted (a duplicate is a broken registry, never a no-op)."""
    return sorted(x for x, n in Counter(items).items() if n > 1)


def _check_chat(roles: dict[str, OfficeRole], slot: Iterable[str], readers: Iterable[str], public: Iterable[str]):
    """The chat rules of the module docstring. ``slot`` = office.chat_principals (``actions``),
    ``readers`` = office.chat_reader_principals (``read``), ``public`` = office.public_principals (never
    chat). ``cron`` holds every role's cron principal and cron token env; ``writes`` every run, write,
    chat-only, approve and journal tool."""
    slot, readers = frozenset(slot) - frozenset(readers), frozenset(readers) - frozenset(slot)
    cron = {x for r in roles.values() for x in (r.principal, r.token_env)}
    chats = {r.name: r.chat_servers or _NO_CHAT for r in roles.values()}
    writes = {*RUN_TOOLS, *READ_ONLY_RUN_TOOLS, *CHAT_ONLY_TOOLS, CAPABILITY_GAP_TOOL}
    writes |= {t for r in roles.values() for t in (*r.write_tools, *chats[r.name].approve, *chats[r.name].journal)}
    for role in roles.values():
        chat, reading = chats[role.name], role.chat == "read"
        _refuse(f"role {role.name!r}", (
            (role.chat == "actions" and chat.principal not in slot - cron,
             f"chat needs a chat-slot principal {sorted(slot)}, not {chat.principal!r}"),
            (reading and chat.principal not in readers - cron,
             f"chat `read` needs a chat reader {sorted(readers)}, not {chat.principal!r}"),
            (chat.token_env in cron, f"chat token_env {chat.token_env!r} is a cron token_env"),
            (reading and _sharing(role.name, chats), "its chat reader / chat token_env is shared with {}"),
            (sorted(set(chat.read) & writes), "chat_servers.read carries write / run tools {}"),
            (sorted(set(chat.read) & set(role.read_tools)) or _twice(chat.read), "chat_servers.read repeats {}"),
            (role.principal in public and role.chat != "none",
             f"its cron principal {role.principal!r} is public-only, so it never chats"),
        ))  # fmt: skip


def _check_chat_skills(roles: dict[str, OfficeRole]) -> None:
    """Chat skills are followed in conversation, never run: each is owned by one role and is no role's
    run skill (``skills``, ``also_uses`` or a per-pot job's)."""
    owned = [s for r in roles.values() for s in r.chat_skills]
    run_skills = {s for r in roles.values() for s in (*r.skills, *r.also_uses, *_pot_job_skills(r))}
    _refuse("chat_skills", ((_twice(owned), "owned by several roles {}"),
                            (sorted(set(owned) & run_skills), "are never run skills {}")))  # fmt: skip


def _sharing(name: str, chats: dict[str, ChatServers]) -> list[str]:
    """The other roles whose chat principal or chat token env is also role ``name``'s."""
    mine = {chats[name].principal, chats[name].token_env}
    return [n for n, c in chats.items() if n != name and mine & {c.principal, c.token_env}]


def _pot_job_skills(role: OfficeRole) -> tuple[str, ...]:
    """Every skill the role's per-pot jobs run (@coach's reviews and pre-open checks), else none."""
    return role.pot_jobs.all_skills if role.pot_jobs else ()


def validate(
    roles: dict[str, OfficeRole],
    *,
    tool_names: Iterable[str] | None = None,
    chat_principals: Iterable[str] = DEFAULT_CHAT_PRINCIPALS,
    chat_reader_principals: Iterable[str] = DEFAULT_CHAT_READER_PRINCIPALS,
    public_principals: Iterable[str] = DEFAULT_PUBLIC_PRINCIPALS,
) -> None:
    """Every rule on the whole office; the first broken one raises ``RoleFileError``.

    - exactly the office's roles (``ROLE_NAMES``);
    - each role's shape (workspace placeholder, chat mode and servers, read-only limits, subjects) and
      tools (none listed twice, pot / journal tools on chat servers only, all real with ``tool_names``);
    - the chat rules of the module docstring, against the office's chat-slot principals, chat readers
      and public principals (roles.yaml ``office``; defaults mirror alt-agi's settings);
    - no shared workspace, and at most one role owns the per-pot jobs.
    """
    if set(roles) != set(ROLE_NAMES):
        _fail(f"roles must be {list(ROLE_NAMES)}, got {list(roles)}")
    known = frozenset(tool_names) if tool_names is not None else None
    for role in roles.values():
        _check_shape(role)
        _check_tools(role, known)
    _check_chat(roles, chat_principals, chat_reader_principals, public_principals)
    _check_chat_skills(roles)
    workspaces = Counter(r.workspace for r in roles.values())
    if shared := [w for w, n in workspaces.items() if n > 1]:
        _fail(f"workspaces shared by several roles {shared}")
    if len([r for r in roles.values() if r.pot_jobs]) > 1:
        _fail("only one role may own the per-pot jobs")


def _exactly_once(kind: str, owners: dict[str, list[str]], known: set[str]) -> None:
    unknown = sorted(set(owners) - known)
    if unknown:
        _fail(f"unknown {kind}s {unknown}")
    unowned = sorted(known - set(owners))
    if unowned:
        _fail(f"{kind}s without a role {unowned}")
    shared = {k: v for k, v in owners.items() if len(v) > 1}
    if shared:
        _fail(f"{kind}s owned by several roles {shared}")


def check_ownership(
    roles: dict[str, OfficeRole], *, skills: Iterable[str] | None = None, jobs: Iterable[str] | None = None
) -> None:
    """Every skill and every cron job belongs to exactly one role."""
    if skills is not None:
        owners: dict[str, list[str]] = {}
        for role in roles.values():
            for skill in role.skills:
                owners.setdefault(skill, []).append(role.name)
            if role.pot_jobs and (extra := set(role.pot_jobs.all_skills) - set(role.skills)):
                _fail(f"{role.name}.pot_jobs runs skills it does not own {sorted(extra)}")
        run_skill = sorted({s for r in roles.values() for s in r.chat_skills} & set(skills))
        _refuse("chat_skills", ((run_skill, "are never alt-agi run skills (AGENT_SKILLS) {}"),))
        _exactly_once("skill", owners, set(skills))
        if unknown := {s for r in roles.values() for s in r.also_uses} - set(skills):
            _fail(f"also_uses names unknown skills {sorted(unknown)}")
    if jobs is not None:
        job_owners: dict[str, list[str]] = {}
        for role in roles.values():
            for job in role.jobs:
                job_owners.setdefault(job, []).append(role.name)
        _exactly_once("job", job_owners, set(jobs))


def role_of_job(roles: dict[str, OfficeRole], job: str) -> OfficeRole:
    for role in roles.values():
        if job in role.jobs:
            return role
    _fail(f"job {job!r} belongs to no role")


# ── rendering: one Hermes profile per role ───────────────────────────────────


def _server(url_token_env: str, tools: Iterable[str], trust: str) -> dict[str, Any]:
    """One MCP server entry of a Hermes profile: alt-agi's ``/mcp`` URL, the bearer token as a
    ``${VAR}`` placeholder the deploy fills (never the token itself), Hermes' trust level for the
    server (``full``, or ``untrusted`` = each call waits for an approver) and the only tools it shows."""
    return {
        "url": "${ALT_AGI_MCP_URL}",
        "headers": {"Authorization": f"Bearer ${{{url_token_env}}}"},
        "trust": trust,
        "timeout": 120,
        "tools": {"include": list(tools), "resources": False, "prompts": False},
    }


def mcp_servers(role: OfficeRole) -> dict[str, Any]:
    """The role's MCP servers: only its tools, under its principal's token. Cron servers are
    ``trust: full`` (alt-agi verifies every run); chat writes are ``untrusted`` (Hermes' approval)."""
    servers: dict[str, Any] = {READ_SERVER: _server(role.token_env, role.read_tools, "full")}
    if role.write_tools:
        servers[WRITE_SERVER] = _server(role.token_env, role.write_tools, "full")
    token = role.chat_servers.token_env if role.chat_servers else ""
    servers.update({name: _server(token, tools, trust) for name, tools, trust in _chat_servers_of(role)})
    return servers


def chat_read_tools(role: OfficeRole) -> tuple[str, ...]:
    """The chat read server's tools: the role's reads plus run registration (``actions``) or its
    chat-only reads (``read``, spec 0011: no run tool — a chat reader never runs)."""
    if role.chat_servers is None:
        return ()
    return (*role.read_tools, *role.chat_servers.read, *(RUN_TOOLS if role.chat == "actions" else ()))


def _chat_servers_of(role: OfficeRole) -> list[tuple[str, tuple[str, ...], str]]:
    """(server, tools, trust) of the chat servers with tools: reads (trusted), the writes held for
    Hermes' approval (untrusted) and the trusted journal. A ``read`` role has the first only."""
    chat = role.chat_servers or _NO_CHAT
    specs = ((CHAT_READ, chat_read_tools(role), "full"), (CHAT_WRITE, chat.approve, "untrusted"),
             (CHAT_JOURNAL, chat.journal, "full"))  # fmt: skip
    return [spec for spec in specs if spec[1]]


def platform_toolsets(role: OfficeRole) -> dict[str, list[str]]:
    """Explicit per-platform allowlists (an explicit list — even ``[]`` — is the only set Hermes
    enables there). Named profiles never run the API server; chat follows ``chat``."""
    cron = [READ_SERVER, *([WRITE_SERVER] if role.write_tools else []), *HERMES_TOOLSETS]
    if role.delegation:
        cron.append("delegation")
    chat = [name for name, _, _ in _chat_servers_of(role)]
    return {"api_server": [], "cron": cron, "mattermost": [*chat, *HERMES_TOOLSETS] if chat else []}


# Default-profile parts a role profile never carries: its own servers / toolsets replace them, the
# webhook belongs to the default profile only, approvals only where chat writes exist (`actions`).
_DROPPED = ("mcp_servers", "platform_toolsets", "platforms", "approvals")


def render_profile(role: OfficeRole, base: dict[str, Any]) -> dict[str, Any]:
    """The role's Hermes config.yaml: the base profile's hardening with the role's servers,
    toolsets and Mattermost settings."""
    out = {k: copy.deepcopy(v) for k, v in base.items() if k not in _DROPPED}
    out["mcp_servers"] = mcp_servers(role)
    out["platform_toolsets"] = platform_toolsets(role)
    out["mattermost"] = copy.deepcopy(role.mattermost)
    if role.chat == "actions":
        out["approvals"] = {"approvers": "${MATTERMOST_APPROVERS}", "approvers_only": True}
    return out


_PRE_OPEN_SOUL = (
    "- One pre-open job per pot with a pre-open cadence (`altagi-preopen-<strategy_id>`), due by "
    "{p.deadline} ET, posted to that pot's own channel."
)


_READ_CHAT_SOUL = (
    "- In chat you answer the owner from alt-agi records, read-only: name the record behind each fact, never "
    "begin a run or write anything, and hand a request to change something to the role that owns it."
)


def render_soul(role: OfficeRole, roles: dict[str, OfficeRole]) -> str:
    """The role's persona file (Hermes SOUL.md): who it is, where it works, what it owns, its
    limits and hand-offs, and who else is in the office."""
    lines = [f"# @{role.name} — {role.title}", "", role.persona, "", "## Where you work", ""]
    lines.append(f"Your scheduled results are posted to {role.channel}; post results only.")
    if role.chat == "read":
        lines += ["", _READ_CHAT_SOUL, *(f"- In chat, follow the `{s}` skill." for s in role.chat_skills)]
    lines += ["", "## What you own", ""]
    owned = ", ".join(f"`{s}`" for s in role.skills) or "no skills yet"
    lines.append(f"- Skills: {owned}.")
    for slot in role.schedule:
        due = f" — due by {slot.deadline} ET" if slot.deadline else " — event-triggered"
        monthly = " on the month's first trading day only" if slot.first_session else ""
        lines.append(f"- Job `{slot.job}`{due}{monthly}.")
    if role.pot_jobs:
        lines.append("- One job per advisory pot (`altagi-pot-<strategy_id>`), posted to that pot's own channel.")
        lines += [_PRE_OPEN_SOUL.format(p=role.pot_jobs.pre_open)] if role.pot_jobs.pre_open else []
    lines += ["", "## Your limits", "", *(f"- {x}" for x in role.limits)]
    lines += ["", "## Hand-offs", "", *(f"- {x}" for x in role.handoffs)]
    lines += [
        "- Hand work over through records, the alt-agi tools or one bounded request; never act on another bot's post.",
        "",
        "## The office",
        "",
        *(f"- @{r.name} — {r.title} ({r.channel})" for r in roles.values()),
        "",
    ]
    return "\n".join(lines)


def base_profile(doc: dict[str, Any]) -> dict[str, Any]:
    rel = str((doc.get("office") or {}).get("base_profile") or "altagi/config.yaml")
    return yaml.safe_load((_HERMES_DIR / rel).read_text())


HEADER = (
    "# Hermes profile for the alt-agi office role `{name}` — GENERATED by `alt-agi export-hermes-config`\n"
    "# from agent-profiles/hermes/roles.yaml over the base profile's hardening; do not edit the export.\n"
    "# Mount at /opt/data/profiles/{name}/config.yaml with SOUL.md beside it. The environment the deploy\n"
    "# (rrbanda/alt-infra) provides to this profile: the ${{VAR}} placeholders in this file plus\n"
    "# API_SERVER_KEY, which Hermes reads itself (its per-profile API key): {envs}.\n"
)


def profile_envs(role: OfficeRole) -> list[str]:
    """The environment the deploy provides to this role's profile: its cron token, channel id and the MCP
    URL; a chatting role's chat token (never the cron token, checked by ``validate``);
    ``MATTERMOST_APPROVERS`` only where chat writes wait for Hermes' approval (``actions``); and
    ``API_SERVER_KEY``, the profile's own Hermes API key, which Hermes reads itself (not a ``${VAR}`` in
    the config) and which must equal ``ALT_AGI_AGENT_API_KEY`` (hermes-cron-sync uses one key; spec 0013)."""
    chat = role.chat_servers or _NO_CHAT
    approvers = ("MATTERMOST_APPROVERS",) if role.chat == "actions" else ()
    envs = {role.token_env, role.workspace_env, "ALT_AGI_MCP_URL", "API_SERVER_KEY", chat.token_env, *approvers}
    return sorted(envs - {""})


def export_role_profiles(dest: Path, *, tool_names: Iterable[str] | None = None) -> list[str]:
    """Write ``dest/<role>/config.yaml`` and ``dest/<role>/SOUL.md`` for every role."""
    doc = load_document()
    roles = load_roles(tool_names=tool_names)
    base = base_profile(doc)
    for role in roles.values():
        target = dest / role.name
        target.mkdir(parents=True, exist_ok=True)
        body = yaml.safe_dump(render_profile(role, base), sort_keys=False, allow_unicode=True, width=100)
        header = HEADER.format(name=role.name, envs=", ".join(profile_envs(role)))
        (target / "config.yaml").write_text(header + body)
        (target / "SOUL.md").write_text(render_soul(role, roles))
    return list(roles)
