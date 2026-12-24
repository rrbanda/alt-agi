"""Scope of an agent write, stamped from the ACTIVE RUN (never chosen by the agent).

* ``active_run`` / ``writable_run``: write tools work only inside an alt-agi agent run,
  and a read-only (operator-copilot) run may use none of them except its answer;
* ``run_scope``: the run's skill, session date, strategy and account environment
  (the ledger row, or the in-memory run while its row is being created);
* ``stamp_scope``: agent-supplied skill / strategy / session date that differ from the
  run are refused with an explanation (H2/M3);
* ``data_scope``: ``public`` only for public-review skills whose cited evidence is all
  public data, else the run's account environment.

Refusals raise :class:`AgentToolRefused`; the MCP layer turns them into tool errors
with the same text.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from alt_agi.agent_tier.evidence import RunScope, all_public, evidence_closure, load_run_scope
from alt_agi.agent_tier.state import ActiveRun


class AgentToolRefused(ValueError):
    """An agent tool call refused by alt-agi (message shown to the agent verbatim)."""


# The authenticated principal of the MCP tool call being served (set by AltAgiMCP.call_tool
# for the duration of the call): selects its run slot — the chat slot for a chat principal.
CALLER: ContextVar[str | None] = ContextVar("altagi_mcp_caller", default=None)


def active_run() -> ActiveRun:
    from alt_agi.agent_tier.service import current_run  # noqa: PLC0415

    run = current_run(CALLER.get())
    if run is None:
        raise AgentToolRefused(
            "No active alt-agi agent run: write tools only work inside a run "
            "started by alt-agi (post-close debrief or POST /v1/agent/runs)."
        )
    return run


def writable_run(tool: str) -> ActiveRun:
    """The active run, refusing every write tool in a read-only (operator-copilot) run.
    publish_advisory_analysis is the only write such a run has (its skill's only kind is
    COPILOT_ANSWER, and REST provenance re-checks it)."""
    from alt_agi.agent_tier.service import OPERATOR_COPILOT_SKILL  # noqa: PLC0415

    run = active_run()
    if run.skill == OPERATOR_COPILOT_SKILL:
        raise AgentToolRefused(
            f"{tool} is not available in a read-only operator-copilot run — answer with "
            "publish_advisory_analysis(analysis_kind=COPILOT_ANSWER) only"
        )
    return run


async def run_scope(run: ActiveRun) -> RunScope:
    scope = await load_run_scope(run.run_id)
    if scope is None:  # the ledger row is created before the run becomes active
        scope = RunScope(
            run.run_id,
            run.skill,
            run.session_date,
            getattr(run, "strategy_id", None) or "ALT-ORB-01",
            getattr(run, "environment", None) or "paper",
        )
    return scope


def mismatch(field: str, given: Any, expected: Any) -> AgentToolRefused:
    return AgentToolRefused(
        f"{field} {given!r} does not match this run's {field} {expected!r}. alt-agi sets "
        f"{field} from the run; omit it or pass {expected!r}."
    )


@dataclass(frozen=True)
class RequestedScope:
    """Scope values an agent passed (None = omitted)."""

    skill: str | None = None
    strategy_id: str | None = None
    session_date: str | None = None


def stamp_scope(scope: RunScope, requested: RequestedScope) -> str | None:
    """Refuse requested values that differ from the run; return the session date to stamp."""
    if requested.skill and requested.skill != scope.skill:
        raise mismatch("skill_name", requested.skill, scope.skill)
    if requested.strategy_id and requested.strategy_id != scope.strategy_id:
        raise mismatch("strategy_id", requested.strategy_id, scope.strategy_id)
    if requested.session_date and scope.session_date and requested.session_date != scope.session_date:
        raise mismatch("session_date", requested.session_date, scope.session_date)
    return scope.session_date or requested.session_date


async def own_closure(run_id: str, cited: list[str]) -> dict[str, dict[str, Any]]:
    """The cited ledger entries (+ calc inputs) minted in ``run_id``."""
    closure = await evidence_closure(list(cited))
    return {k: v for k, v in closure.items() if v.get("run_id") == run_id}


async def data_scope(run_id: str, scope: RunScope, cited: list[str]) -> str:
    """``public`` for a public-review skill whose cited evidence is all public, else the
    run's account environment. Ids not in the run's ledger are left to grounding, which
    refuses them with "unknown evidence id": judging them here made one mistyped id a
    misleading 403 on the account environment (#175)."""
    from alt_agi.agent_tier.skill_outputs import spec_for  # noqa: PLC0415

    spec = spec_for(scope.skill)
    if spec is not None and spec.scope == "public":
        own = await own_closure(run_id, cited)
        if all_public([i for i in dict.fromkeys(cited) if i in own], own):
            return "public"
    return scope.environment
