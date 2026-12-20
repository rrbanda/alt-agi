"""A clean deterministic profile check is a justified no-op for a profile skill.

The cited read must be this run's ``get_intelligence`` of the profile-check record
(``skill_name=profile-check``, ``model_id=deterministic``) whose typed output is clean.
A snapshot the client posted, including one with ``clean: true``, does not count.
"""

from __future__ import annotations

from typing import Any

from alt_agi.agent_tier.evidence import ledger, load_run_scope


def deterministic_check_is_clean(payload: dict[str, Any]) -> bool:
    """True only for the 16:05 profile-check record whose typed output is clean."""
    if payload.get("skill_name") != "profile-check" or payload.get("model_id") != "deterministic":
        return False
    typed = payload.get("typed_output")
    return isinstance(typed, dict) and typed.get("clean") is True


def _strategy(payload: dict[str, Any]) -> str | None:
    ctx = payload.get("context")
    if isinstance(ctx, dict) and isinstance(ctx.get("strategy_id"), str):
        return ctx["strategy_id"]
    strategy = payload.get("strategy_id")
    return strategy if isinstance(strategy, str) else None


async def clean_record_no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    scope = await load_run_scope(run_id)
    if scope is None:
        return [f"unknown run {run_id!r}"]
    entries = await ledger().get_many(list(dict.fromkeys(evidence_ids)))
    own = [e for e in entries.values() if e["run_id"] == run_id and e.get("payload_kept")]
    for entry in own:
        payload = entry.get("payload")
        if entry.get("tool") != "get_intelligence" or not isinstance(payload, dict):
            continue
        if deterministic_check_is_clean(payload) and _strategy(payload) == scope.strategy_id:
            return []
    return [
        "no-op not justified: cite this run's get_intelligence read of the clean profile-check record "
        f"for strategy_id {scope.strategy_id!r}"
    ]
