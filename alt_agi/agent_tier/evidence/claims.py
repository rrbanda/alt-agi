"""Per-finding data environment of the claims extracted from one advisory record."""

from __future__ import annotations

from typing import Any

from alt_agi.agent_tier.evidence.entries import evidence_closure, ids
from alt_agi.agent_tier.evidence.exposure import (
    RunExposure,
    claim_is_public,
    claim_record_ids,
    claim_text_leaks,
    run_exposure,
)
from alt_agi.agent_tier.evidence.run_scope import default_environment, load_run_scope


async def _cited_environments(
    items: list[dict[str, Any]], run_id: str, record_environment: str | None
) -> list[str | None]:
    """``public`` for each item whose own citations and named records are all public."""
    if record_environment == "public":
        return ["public"] * len(items)
    closure = await evidence_closure([g for it in items for g in ids(it.get("grounded_in"))])
    return [
        "public"
        if claim_is_public(ids(it.get("grounded_in")), claim_record_ids(it), closure, run_id)
        else record_environment
        for it in items
    ]


async def _fallback_environment(run_id: str, record_environment: str | None) -> str:
    scope = await load_run_scope(run_id)
    return (
        (record_environment if record_environment != "public" else None)
        or (scope.environment if scope is not None else None)
        or default_environment()
    )


def _leaks(item: dict[str, Any], exposure: RunExposure) -> bool:
    return bool(exposure.unverifiable or claim_text_leaks(item, exposure))


async def claim_environments(
    items: list[dict[str, Any]], *, run_id: str, skill: str | None, record_environment: str | None
) -> list[str | None]:
    """Per-finding environment for the findings extracted from one advisory record.

    The record's own environment is conservative (public only if ALL its evidence is
    public). A finding of a public-review skill is narrower: it is ``public`` when the
    evidence and records IT cites are all public (``claim_is_public``), so a public-only
    defect in a mixed audit (regime + paper ranking) is still escalation-eligible.

    Leak guard: a public finding from a run that read non-public evidence is downgraded
    to the run's environment when any of its free-text fields (statement, expected,
    observed, check, fix_area) names an id or ticker found only in that non-public
    evidence (``claim_text_leaks``), or when that evidence's payload was not kept (cannot
    be checked). Everything else keeps the record's environment."""
    from alt_agi.agent_tier.skill_outputs import spec_for  # noqa: PLC0415

    spec = spec_for(skill)
    if spec is None or spec.scope != "public" or not items:
        return [record_environment] * len(items)
    envs = await _cited_environments(items, run_id, record_environment)
    if "public" not in envs:
        return envs
    exposure = await run_exposure(run_id)
    if not exposure.read_non_public:
        return envs
    fallback = await _fallback_environment(run_id, record_environment)
    return [fallback if env == "public" and _leaks(it, exposure) else env for env, it in zip(envs, items, strict=False)]
