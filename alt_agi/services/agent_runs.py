"""The active agent run, as seen by the use cases (no agent-tier import).

The agent tier admits at most one run at a time; its runtime state
(:class:`AgentTierState`, a slot on ``alt_agi.runtime.AppRuntime``) lives here so the
services that police agent writes (provenance, experiment caps) can look the active run
up without importing ``alt_agi.agent_tier``. The agent tier re-exports these names
(``agent_tier.state``, ``agent_tier.service``).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from alt_agi.runtime import get_runtime

# Runs only through POST /v1/copilot/requests (trigger "copilot"): it needs a request id and
# the user's text, so it is neither schedulable nor startable via POST /v1/agent/runs.
COPILOT_SKILL = "strategy-copilot"
# Operator Copilot (mode "ask"): read-only answers to operator questions over recorded data.
OPERATOR_COPILOT_SKILL = "operator-copilot"
COPILOT_SKILLS = frozenset({COPILOT_SKILL, OPERATOR_COPILOT_SKILL})
COPILOT_TRIGGER = "copilot"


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
    active: ActiveRun | None = None  # the run agent writes are attributed to (one at a time)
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


def current_run() -> ActiveRun | None:
    """The run that agent writes are attributed to (None → agent writes are refused).

    The active run is process-global, so provenance also refuses a write by any
    non-agent principal that cites it (or any ``agr_`` run id) as producer_run_id.
    """
    return agent_tier_state().active


__all__ = [
    "COPILOT_SKILL",
    "COPILOT_SKILLS",
    "COPILOT_TRIGGER",
    "OPERATOR_COPILOT_SKILL",
    "ActiveRun",
    "AgentTierState",
    "agent_tier_state",
    "current_run",
]
