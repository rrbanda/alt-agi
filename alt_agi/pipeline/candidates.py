"""Which CANDIDATES snapshots the opening-range chain ranks.

Every trusted CANDIDATES snapshot is ranked exactly as before the persona profiles existed
(ALT-ORB-01, a future ORB variant, a snapshot without a strategy_id). Only a builtin advise
persona's snapshots are skipped: they are that persona's research, not the gate's input. The
rule is a code constant — no profile-table read can stop ALT-ORB-01's ranking.
"""

from __future__ import annotations

import logging
from typing import Any

from alt_agi.contracts.profile import ADVISE_STRATEGY_IDS

logger = logging.getLogger("alt_agi.pipeline.runner")


def rankable(snapshots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``snapshots`` without the builtin advise personas' (logged)."""
    out = []
    for snap in snapshots:
        strategy_id = (snap.get("context") or {}).get("strategy_id")
        if strategy_id in ADVISE_STRATEGY_IDS:
            logger.info(
                "pipeline: skip snapshot chain snap=%s strategy=%s (advise persona)",
                snap.get("snapshot_id"),
                strategy_id,
            )
            continue
        out.append(snap)
    return out
