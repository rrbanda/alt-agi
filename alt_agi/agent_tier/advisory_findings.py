"""Post-publish hook: an agent's AdvisoryAnalysis claims become reviewable agent_findings.

Injected into ``services.intelligence.publish_intelligence`` by the interface layer
(``PublishIntelligence.on_advisory``) so the service never imports the agent tier.
Never affects the write: every failure is logged and swallowed.
"""

from __future__ import annotations

import logging
from typing import Any

from alt_agi.agent_tier.evidence import claim_environments
from alt_agi.services.provenance import is_agent_principal
from alt_agi.storage.agent_findings import AgentFindingsRepo, extract_findings
from alt_agi.storage.duckdb_database import get_duck

logger = logging.getLogger("alt_agi.api.intelligence")


async def record_agent_findings(body: dict[str, Any], producer: str) -> None:
    if not is_agent_principal(producer):
        return
    ctx = body.get("context") or {}
    if ctx.get("source_type") == "SHADOW_SIMULATION":
        return  # evaluation replays create no findings (never reviewed, escalated or counted)
    try:
        typed = body.get("typed_output") or {}
        # Each finding's environment comes from the evidence IT cites (a public-only defect
        # of a mixed audit stays public); the record's own scope is unchanged.
        item_envs = await claim_environments(
            extract_findings(typed),
            run_id=body["producer_run_id"],
            skill=body.get("skill_name"),
            record_environment=ctx.get("environment"),
        )
        await AgentFindingsRepo(get_duck()).record_from_advisory(
            intelligence_id=body["intelligence_id"],
            run_id=body["producer_run_id"],
            typed_output=typed,
            skill=body.get("skill_name"),
            session_date=ctx.get("session_date"),
            strategy_id=ctx.get("strategy_id"),
            environment=ctx.get("environment"),
            item_environments=item_envs,
        )
    except Exception:
        logger.warning("agent findings extraction failed for %s", body.get("intelligence_id"), exc_info=True)
