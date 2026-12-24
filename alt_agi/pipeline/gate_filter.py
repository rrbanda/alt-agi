"""Which CANDIDATES snapshots the ranking chain ranks: only the gate profile's (issue #167).

The ranking's weights and threshold are ALT-ORB-01's, and the worker halves its own size from them, so
another strategy's candidate list is never ranked with them. Snapshots carry the strategy in their
``context`` (API items) or at the top level (stored rows).
"""

from __future__ import annotations

import logging
from typing import Any


logger = logging.getLogger(__name__)

# The only gate profile's strategy id. A literal, not an import: the ORB pipeline never reads profiles
# (tests/unit/test_persona_profile.py); tests/unit/test_pipeline_gate_filter.py pins it to the profile's.
ORB_STRATEGY_ID = "ALT-ORB-01"


def _strategy_of(snapshot: dict[str, Any]) -> str | None:
    ctx = snapshot.get("context")
    if isinstance(ctx, dict) and ctx.get("strategy_id"):
        return str(ctx["strategy_id"])
    value = snapshot.get("strategy_id")
    return str(value) if value else None


def gate_profile_candidates(snapshots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept = []
    for snap in snapshots:
        strategy = _strategy_of(snap)
        if strategy == ORB_STRATEGY_ID:
            kept.append(snap)
        else:
            logger.warning(
                "pipeline: not ranking CANDIDATES snapshot %s of strategy %r (only %s is the gate profile)",
                snap.get("snapshot_id"),
                strategy,
                ORB_STRATEGY_ID,
            )
    return kept
