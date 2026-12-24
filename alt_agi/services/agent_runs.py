"""The active agent run, as seen by the use cases (no agent-tier import).

The agent tier admits at most one run at a time per SLOT: the main slot (alt-agi's schedule,
POST /v1/agent/runs, copilot and Hermes cron/webhook runs), the chat slot (``chat-action``
runs begun by an AGENT_CHAT_PRINCIPALS principal from Hermes' Mattermost platform) and the
office slot (the office skills @chief begins, CHIEF_PRINCIPALS; spec 0009), so a chat action
or an office job never blocks a scheduled run. Its runtime state
(:class:`AgentTierState`, a slot on ``alt_agi.runtime.AppRuntime``) lives here so the
services that police agent writes (provenance, experiment caps) can look the active run
up without importing ``alt_agi.agent_tier``. The agent tier re-exports these names
(``agent_tier.state``, ``agent_tier.service``).

Who resolves to which run (``current_run``) — fail closed: a chat principal → the chat slot;
a chief principal → the office run it began itself (``requested_by``), else none; any other
agent principal → the main slot; every other principal (holmesgpt, the run reader, the chat
readers of spec 0011 — ``CHAT_READER_PRINCIPALS``, @chief's / @product's read-only chat —, role
principals, dashboards) → NO run. Calls without a principal (no HTTP request, e.g.
``/v1/agent/status``) and the anonymous test principal (auth off) keep the main slot.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from alt_agi.config import settings
from alt_agi.runtime import get_runtime

# Runs only through POST /v1/copilot/requests (trigger "copilot"): it needs a request id and
# the user's text, so it is neither schedulable nor startable via POST /v1/agent/runs.
COPILOT_SKILL = "strategy-copilot"
PROFILE_COPILOT_SKILL = "profile-copilot"
# Operator Copilot (mode "ask"): read-only answers to operator questions over recorded data.
OPERATOR_COPILOT_SKILL = "operator-copilot"
COPILOT_SKILLS = frozenset({COPILOT_SKILL, OPERATOR_COPILOT_SKILL, PROFILE_COPILOT_SKILL})
COPILOT_TRIGGER = "copilot"
# Begun from chat (Hermes' Mattermost platform) by an AGENT_CHAT_PRINCIPALS principal: one
# human-approved action (an experiment proposal or an advisory note), in the chat slot.
CHAT_SKILL = "chat-action"
# Skills a chat principal may begin in the chat slot: chat-action, and @quant's Strategy Lab intake and
# spec runs (spec 0017). Each run is one conversation step whose write the server attributes to it.
CHAT_SKILLS = frozenset({CHAT_SKILL, "strategy-intake", "strategy-spec"})
CHAT_TRIGGER = "chat"


@dataclass(frozen=True)
class ActiveRun:
    run_id: str
    skill: str
    model_id: str
    session_date: str | None
    strategy_id: str = "ALT-ORB-01"
    environment: str = "paper"
    # the principal that began the run (office runs are bound to it; None = alt-agi started it)
    requested_by: str | None = None


@dataclass
class AgentTierState:
    active: ActiveRun | None = None  # main slot: the run agent writes are attributed to (one at a time)
    chat: ActiveRun | None = None  # chat slot: the chat-action run of the chat principal(s)
    office: ActiveRun | None = None  # office slot: the office-skill run of the chief principal that began it
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # serialises run admission
    tasks: set[asyncio.Task] = field(default_factory=set)  # in-flight run executions
    # (run_id, principal) — the agent principal whose reads are recorded in that run's ledger
    ledger_owner: tuple[str, str] | None = None
    confirmed_idle: set[str] = field(default_factory=set)  # harness run ids the gateway reported terminal
    deferrals: dict[tuple[str, str], str] = field(default_factory=dict)  # (skill, date) -> why not started
    schedule_error_logged: str | None = None  # last AGENT_SCHEDULE parse error logged (log once)


def agent_tier_state() -> AgentTierState:
    """This process's agent-tier runtime state (active run, lock, tasks, deferrals)."""
    return get_runtime().slot(AgentTierState)


def is_chat_principal(name: str | None) -> bool:
    """An AGENT_CHAT_PRINCIPALS name that is also an agent principal (else it gets no slot)."""
    from alt_agi.config.roles import Role, role_registry  # noqa: PLC0415

    return bool(name) and name in settings.agent_chat_principals and name in role_registry().names(Role.AGENT)


def is_chief_principal(name: str | None) -> bool:
    """A CHIEF_PRINCIPALS name: read-only everywhere, except its own office run (spec 0009)."""
    from alt_agi.config.roles import Role, role_registry  # noqa: PLC0415

    return role_registry().has(name, Role.CHIEF)


def _keeps_main_slot(name: str | None) -> bool:
    """No principal (an in-process call) or the anonymous test principal (auth off)."""
    from alt_agi.config.roles import ANONYMOUS_TEST_PRINCIPAL  # noqa: PLC0415

    return not name or (name == ANONYMOUS_TEST_PRINCIPAL and not settings.require_auth)


def office_run_of(name: str | None) -> ActiveRun | None:
    """The office run ``name`` began itself (None for anyone else, another chief included)."""
    run = agent_tier_state().office
    return run if run is not None and name and run.requested_by == name else None


def current_run(principal: str | None = None) -> ActiveRun | None:
    """The run ``principal``'s writes are attributed to (None → refused): the chat slot for a
    chat principal, the chief's own office run for a chief principal, the main slot for any
    other agent principal and for calls without a principal; no run for everyone else.

    Provenance also refuses a write by any other principal that cites an active run (or any
    ``agr_`` run id) as producer_run_id, and a run principal citing another slot's run.
    """
    from alt_agi.config.roles import Role, role_registry  # noqa: PLC0415

    st = agent_tier_state()
    if _keeps_main_slot(principal):
        return st.active
    if is_chat_principal(principal):
        return st.chat
    if is_chief_principal(principal):
        return office_run_of(principal)
    return st.active if role_registry().has(principal, Role.AGENT) else None


def active_runs() -> list[ActiveRun]:
    """Every active run (main slot, then chat slot, then office slot)."""
    st = agent_tier_state()
    return [r for r in (st.active, st.chat, st.office) if r is not None]


def active_run_by_id(run_id: str | None) -> ActiveRun | None:
    ref = (run_id or "").strip()
    return next((r for r in active_runs() if ref and r.run_id == ref), None)


__all__ = [
    "CHAT_SKILL",
    "CHAT_SKILLS",
    "CHAT_TRIGGER",
    "COPILOT_SKILL",
    "COPILOT_SKILLS",
    "COPILOT_TRIGGER",
    "OPERATOR_COPILOT_SKILL",
    "PROFILE_COPILOT_SKILL",
    "ActiveRun",
    "AgentTierState",
    "active_run_by_id",
    "active_runs",
    "agent_tier_state",
    "current_run",
    "is_chat_principal",
    "is_chief_principal",
    "office_run_of",
]
