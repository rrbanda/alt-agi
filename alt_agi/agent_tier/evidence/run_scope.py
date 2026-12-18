"""Run scope (H2/M3): every agent record must match the run that produced it — skill,
expected output, session date, strategy and data environment (``scope_errors``)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from alt_agi.agent_tier.evidence.entries import Entries, as_dict
from alt_agi.agent_tier.evidence.exposure import all_public
from alt_agi.storage.duckdb_database import get_duck


@dataclass(frozen=True)
class RunScope:
    run_id: str
    skill: str
    session_date: str | None
    strategy_id: str
    environment: str  # account environment (paper | live)
    args: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


def default_strategy() -> str:
    from alt_agi.config import settings  # noqa: PLC0415

    return settings.AGENT_SCHEDULE_STRATEGY_ID or "ALT-ORB-01"


def default_environment() -> str:
    from alt_agi.config import settings  # noqa: PLC0415

    return settings.AGENT_SCHEDULE_ENVIRONMENT or "paper"


def scope_from_row(row: dict[str, Any]) -> RunScope:
    args = as_dict(row.get("args"))
    return RunScope(
        run_id=row["run_id"],
        skill=row.get("skill") or "",
        session_date=row.get("session_date") or args.get("session_date") or None,
        strategy_id=str(args.get("strategy_id") or default_strategy()),
        environment=str(args.get("environment") or default_environment()),
        args=dict(args),
    )


async def load_run_scope(run_id: str) -> RunScope | None:
    from alt_agi.storage.agent_runs import AgentRunRepo  # noqa: PLC0415

    row = await AgentRunRepo(get_duck()).get(run_id)
    return scope_from_row(row) if row else None


def cited_ids(body: dict[str, Any]) -> list[str]:
    """The string evidence ids of a record's ``evidence[]``."""
    cited: list[Any] = [e.get("evidence_id") for e in body.get("evidence") or [] if isinstance(e, dict)]
    return [c for c in cited if isinstance(c, str)]


def _skill_errors(body: dict[str, Any], scope: RunScope) -> list[str]:
    from alt_agi.agent_tier.skill_outputs import is_expected_output, spec_for  # noqa: PLC0415

    errors: list[str] = []
    typed = as_dict(body.get("typed_output"))
    tot = body.get("typed_output_type")
    spec = spec_for(scope.skill)
    if body.get("skill_name") != scope.skill:
        errors.append(f"skill_name {body.get('skill_name')!r} does not match the run's skill {scope.skill!r}")
    if spec is not None and not is_expected_output(scope.skill, tot, typed):
        allowed = [f"AdvisoryAnalysis/{k}" for k in spec.kinds] + list(spec.typed)
        got = f"{tot}/{typed.get('analysis_kind')}" if tot == "AdvisoryAnalysis" else tot
        errors.append(f"skill {scope.skill!r} may publish only {allowed}; got {got!r}")
    return errors


def _session_date_errors(body: dict[str, Any], scope: RunScope) -> list[str]:
    if not scope.session_date:
        return []
    errors: list[str] = []
    ctx = as_dict(body.get("context"))
    typed = as_dict(body.get("typed_output"))
    if ctx.get("session_date") != scope.session_date:
        errors.append(
            f"context.session_date {ctx.get('session_date')!r} does not match the run's "
            f"session_date {scope.session_date!r}"
        )
    if typed.get("session_date") not in (None, scope.session_date):
        errors.append(
            f"typed_output.session_date {typed.get('session_date')!r} does not match the run's "
            f"session_date {scope.session_date!r}"
        )
    return errors


def _environment_errors(body: dict[str, Any], scope: RunScope, entries: Entries) -> list[str]:
    from alt_agi.agent_tier.skill_outputs import spec_for  # noqa: PLC0415

    env = as_dict(body.get("context")).get("environment")
    if env != "public":
        if env != scope.environment:
            return [f"environment {env!r} does not match the run's environment {scope.environment!r}"]
        return []
    spec = spec_for(scope.skill)
    if spec is None or spec.scope != "public":
        return [f"skill {scope.skill!r} analyses the {scope.environment!r} account; it cannot publish public records"]
    if not all_public(cited_ids(body), entries):
        return [
            "environment 'public' requires every cited evidence entry to be public data "
            f"(PUBLIC_OBSERVATION records / market data); use the run's environment "
            f"{scope.environment!r}"
        ]
    return []


def scope_errors(body: dict[str, Any], scope: RunScope, entries: Entries) -> list[str]:
    """The record must belong to the run that produced it (server-stamped by the MCP tools)."""
    errors = _skill_errors(body, scope) + _session_date_errors(body, scope)
    strategy_id = as_dict(body.get("context")).get("strategy_id")
    if strategy_id != scope.strategy_id:
        errors.append(f"strategy_id {strategy_id!r} does not match the run's strategy {scope.strategy_id!r}")
    return errors + _environment_errors(body, scope, entries)
