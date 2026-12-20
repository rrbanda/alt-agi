"""Validate a short thesis stored as research for the short-seller profile."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from alt_agi.contracts.core import SourceType
from alt_agi.contracts.profile import SHORT_STRATEGY_ID
from alt_agi.contracts.short_thesis import ShortThesis

_ACCOUNT = {SourceType.PAPER_ACTUAL.value, SourceType.LIVE_ACTUAL.value}


def short_thesis_errors(body: dict[str, Any]) -> list[str]:
    """Errors for the short profile's research snapshot. Empty for every other snapshot."""
    if body.get("snapshot_type") != "RESEARCH":
        return []
    raw_context = body.get("context")
    context = raw_context if isinstance(raw_context, dict) else {}
    if context.get("strategy_id") != SHORT_STRATEGY_ID:
        return []
    if context.get("source_type") not in _ACCOUNT:
        return ["A short thesis is paper or live account research."]
    payload = body.get("payload")
    if not isinstance(payload, dict):
        return ["A short thesis needs a payload."]
    try:
        ShortThesis.model_validate(payload)
    except ValidationError as exc:
        return [_thesis_error(error) for error in exc.errors()]
    return []


def _thesis_error(error: Any) -> str:
    loc = error["loc"]
    field = loc[0] if loc else "payload"
    return f"short thesis: {field}: {error['msg']}"
