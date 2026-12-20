"""The active agent run, as seen by the use cases (no agent-tier import).

The agent tier admits at most one run at a time per SLOT: the main slot (alt-agi's schedule,
POST /v1/agent/runs, copilot and Hermes cron/webhook runs) and the chat slot (``chat-action``
runs begun by an AGENT_CHAT_PRINCIPALS principal from Hermes' Mattermost platform), so a chat
action never blocks a scheduled run. Its runtime state
(:class:`AgentTierState`, a slot on ``alt_agi.runtime.AppRuntime``) lives here so the
services that police agent writes (provenance, experiment caps) can look the active run
up without importing ``alt_agi.agent_tier``. The agent tier re-exports these names
(``agent_tier.state``, ``agent_tier.service``).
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
CHAT_TRIGGER = "chat"


@dataclass(frozen=True)
class ActiveRun:
    run_id: str
    skill: str
    model_id: str
    session_date: str | None
    strategy_id: str = "ALT-ORB-01"
    environment: str = "paper"


@dataclass
class AgentTierState:
    active: ActiveRun | None = None  # main slot: the run agent writes are attributed to (one at a time)
    chat: ActiveRun | None = None  # chat slot: the chat-action run of the chat principal(s)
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


def current_run(principal: str | None = None) -> ActiveRun | None:
    """The run ``principal``'s agent writes are attributed to (None → refused): the chat slot
    for a chat principal, else the main slot (also when no principal is given).

    Provenance also refuses a write by any non-agent principal that cites an active run
    (or any ``agr_`` run id) as producer_run_id, and an agent principal citing the other
    slot's run.
    """
    st = agent_tier_state()
    return st.chat if is_chat_principal(principal) else st.active


def active_runs() -> list[ActiveRun]:
    """Every active run (main slot, then chat slot)."""
    st = agent_tier_state()
    return [r for r in (st.active, st.chat) if r is not None]


def active_run_by_id(run_id: str | None) -> ActiveRun | None:
    ref = (run_id or "").strip()
    return next((r for r in active_runs() if ref and r.run_id == ref), None)


__all__ = [
    "CHAT_SKILL",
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
]
