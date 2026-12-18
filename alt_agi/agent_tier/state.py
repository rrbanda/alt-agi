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

from alt_agi.services.agent_runs import ActiveRun, AgentTierState  # re-exported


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
