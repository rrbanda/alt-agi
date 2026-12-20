"""Per-snapshot opening-range chain.

Market-wide premarket records stay on their own clock in ``runner``. This loop ranks a
CANDIDATES snapshot whose ``strategy_id`` is ALT-ORB-01. That comparison does not read
the profile table: a missing row or a lookup error must not stop the decision of record.
"""

from __future__ import annotations

import logging
from typing import Any

from alt_agi.contracts.profile import ORB_STRATEGY_ID

logger = logging.getLogger("alt_agi.pipeline.runner")


async def run_candidate_chain(
    snapshots: list[dict[str, Any]], *, base: str, headers: dict[str, str], token: str, today: str
) -> None:
    """Rank each ALT-ORB-01 snapshot that does not already have a ranking."""
    from alt_agi.pipeline import runner as runner_mod

    st = runner_mod.state()
    for snap in snapshots:
        snap_id = snap.get("snapshot_id", "")
        strategy_id = (snap.get("context") or {}).get("strategy_id")
        if strategy_id != ORB_STRATEGY_ID:
            logger.info(
                "pipeline: skip snapshot chain snap=%s strategy=%s — not the opening-range gate profile",
                snap_id,
                strategy_id or "",
            )
            continue
        try:
            if await runner_mod._ranking_exists(snap, base, headers, today):
                continue
        except Exception as exc:
            runner_mod._warn_throttled("ranking-check", "pipeline: ranking check failed for snap=%s: %s", snap_id, exc)
            continue
        st.poll_failures.pop("ranking-check", None)
        try:
            await runner_mod._run_pipeline_for_snapshot(snap, base, token, today)
        except Exception as exc:  # the chain records its own errors
            logger.error("pipeline: skill chain crashed snap=%s: %s", snap_id, exc, exc_info=True)
