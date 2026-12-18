"""Agent-tier runtime state — owned by ``alt_agi.runtime.AppRuntime`` (no module globals).

* :class:`AgentTierState` (``service.state()``): the single active run, the run lock,
  in-flight run tasks, the evidence-ledger owner, scheduler deferrals and the gateway
  runs confirmed idle.
* :class:`GatewayProbeCache` (``gateway.state()``): the cached gateway probe result.
* :class:`PostCloseImportState` (``post_close_import.state()``): per-session import progress.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any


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


@dataclass
class GatewayProbeCache:
    cache: dict[str, Any] | None = None
    cache_mono: float = 0.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class PostCloseImportState:
    # session_date -> {"status", "attempts", "last_attempt_mono", "detail", "snapshot_ids", "session_id", ...}
    sessions: dict[str, dict[str, Any]] = field(default_factory=dict)


__all__ = ["ActiveRun", "AgentTierState", "GatewayProbeCache", "PostCloseImportState"]
