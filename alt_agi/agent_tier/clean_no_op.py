"""Justified no-ops of the profile skills: a clean deterministic ProfileCheck (profile-review), and a
month with no activity (profile-feedback).

The cited read must be this run's ``get_profile`` for this run's strategy whose ``check`` is the
deterministic profile check (``skill_name=profile-check``, ``model_id=deterministic``) with
``clean`` true. The flag is computed by the check, never by agent text or a posted snapshot.
"""

from __future__ import annotations

from typing import Any

from alt_agi.agent_tier.evidence import ledger, load_run_scope


def deterministic_check_is_clean(check: Any) -> bool:
    if not isinstance(check, dict):
        return False
    if check.get("skill_name") != "profile-check" or check.get("model_id") != "deterministic":
        return False
    typed = check.get("typed_output")
    return isinstance(typed, dict) and typed.get("clean") is True


async def clean_record_no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    scope = await load_run_scope(run_id)
    if scope is None:
        return [f"unknown run {run_id!r}"]
    entries = await ledger().get_many(list(dict.fromkeys(evidence_ids)))
    for entry in entries.values():
        if not isinstance(entry, dict):
            continue
        payload = entry.get("payload")
        if entry["run_id"] != run_id or entry.get("tool") != "get_profile" or not isinstance(payload, dict):
            continue
        raw = payload.get("profile")
        profile: dict[str, Any] = raw if isinstance(raw, dict) else {}
        if profile.get("strategy_id") == scope.strategy_id and deterministic_check_is_clean(payload.get("check")):
            return []
    return [
        "no-op not justified: cite this run's get_profile read showing the day's deterministic ProfileCheck "
        f"clean for strategy_id {scope.strategy_id!r}"
    ]


async def no_activity_no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    """A feedback run with nothing to say: this run's get_habits read for this run's pot shows no fills
    and no closed trips (computed by alt-agi from the stored book, never agent text)."""
    scope = await load_run_scope(run_id)
    if scope is None:
        return [f"unknown run {run_id!r}"]
    entries = await ledger().get_many(list(dict.fromkeys(evidence_ids)))
    for entry in entries.values():
        payload = entry.get("payload") if isinstance(entry, dict) else None
        if not isinstance(payload, dict) or entry["run_id"] != run_id or entry.get("tool") != "get_habits":
            continue
        quiet = (payload.get("holding") or {}).get("trips") == 0 and (payload.get("turnover") or {}).get("fills") == 0
        if payload.get("strategy_id") == scope.strategy_id and quiet:
            return []
    return [
        "no-op not justified: cite this run's get_habits read showing no fills and no closed trips for "
        f"strategy_id {scope.strategy_id!r}"
    ]
