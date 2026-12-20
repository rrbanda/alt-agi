"""Validate a swing idea stored as a RESEARCH snapshot.

Other research snapshots are unchanged. ALT-ORB-01 is not this profile.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from alt_agi.contracts.core import SourceType
from alt_agi.contracts.profile import SWING_STRATEGY_ID
from alt_agi.contracts.swing import SwingIdea

_ACCOUNT = {SourceType.PAPER_ACTUAL.value, SourceType.LIVE_ACTUAL.value}


def swing_idea_errors(body: dict[str, Any]) -> list[str]:
    """Errors for a swing-profile research snapshot. Empty for every other snapshot."""
    if body.get("snapshot_type") != "RESEARCH":
        return []
    raw_context = body.get("context")
    context = raw_context if isinstance(raw_context, dict) else {}
    if context.get("strategy_id") != SWING_STRATEGY_ID:
        return []
    source = context.get("source_type")
    if source not in _ACCOUNT:
        return ["A swing idea is paper or live account research."]
    payload = body.get("payload")
    if not isinstance(payload, dict):
        return ["A swing idea needs a payload."]
    try:
        SwingIdea.model_validate(payload)
    except ValidationError as exc:
        return [_idea_error(error) for error in exc.errors()]
    return []


def _idea_error(error: Any) -> str:
    loc = error["loc"][0] if error["loc"] else "payload"
    return f"swing idea: {loc}: {error['msg']}"
