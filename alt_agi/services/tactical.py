"""Validate a tactical rule stored as research for that profile."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from alt_agi.contracts.core import SourceType
from alt_agi.contracts.profile import TACT_STRATEGY_ID
from alt_agi.contracts.tactical import TacticalRule

_ACCOUNT = {SourceType.PAPER_ACTUAL.value, SourceType.LIVE_ACTUAL.value}


def tactical_rule_errors(body: dict[str, Any]) -> list[str]:
    """Errors for the tactical profile's research snapshot. Empty for every other snapshot."""
    if body.get("snapshot_type") != "RESEARCH":
        return []
    raw_context = body.get("context")
    context = raw_context if isinstance(raw_context, dict) else {}
    if context.get("strategy_id") != TACT_STRATEGY_ID:
        return []
    if context.get("source_type") not in _ACCOUNT:
        return ["A tactical rule is paper or live account research."]
    payload = body.get("payload")
    if not isinstance(payload, dict):
        return ["A tactical rule needs a payload."]
    try:
        TacticalRule.model_validate(payload)
    except ValidationError as exc:
        return [_error(item) for item in exc.errors()]
    return []


def _error(item: Any) -> str:
    loc = item["loc"]
    field = loc[0] if loc else "payload"
    return f"tactical rule: {field}: {item['msg']}"
