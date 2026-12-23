"""Strategy Lab tools (spec 0017).

Reads (every lab role): the knowledge catalog, ideas, an idea with its spec and trials, the ideas whose
state @quant has not reported. Writes, each only inside the matching run (the REST layer enforces it):

- ``lab_save_idea`` / ``lab_refine_idea``: @quant's ``strategy-intake`` run (chat journal server, a
  record only: no approval prompt);
- ``lab_publish_research``: @analyst's ``strategy-research`` run (public principal);
- ``lab_submit_spec``: @quant's ``strategy-spec`` run, on Hermes' **untrusted** chat server: the call is
  posted in the thread and runs only after the owner approves it. That approval is the pre-registration;
- ``lab_report``: @quant's ``strategy-report`` run, after posting the update in #lab.
"""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import Context
from pydantic import Field

from alt_agi.agent_tier.read_evidence import ReadEvidence, query_ref
from alt_agi.agent_tier.scope import writable_run
from alt_agi.contracts.lab import LabIdea, LabResearchReport
from alt_agi.contracts.strategy_spec import StrategySpec
from alt_agi.mcp_server.core import _call, _compact_result, _record, _refusals_as_tool_errors, mcp

IDEA_ID = Field(pattern=r"^idea_[0-9a-f]{8,32}$", description="A lab idea id (idea_<hex>)")
StateName = Literal[
    "DRAFT", "RESEARCHING", "FEEDBACK", "SPEC_READY", "APPROVED", "BUILDING", "TESTING", "PASSED", "FAILED"
]


@mcp.tool(
    description=(
        "The Strategy Lab knowledge catalog (read-only, published by the alt-backend runner from alt-data): "
        "findings with their do_not_retry lists, datasets and windows, the cost model trials charge "
        "(cost_model.charged_by_trials, bps per side), the pass templates, the global trial count and the SDK "
        "building blocks and v1 limits. Cite its `version` in research; take every cost number from it."
    )
)
@_compact_result
async def get_lab_knowledge(ctx: Context) -> dict[str, Any]:
    data = await _call(ctx, "GET", "/v1/lab/knowledge")
    return await _record(
        ctx,
        data,
        ReadEvidence(
            "get_lab_knowledge",
            {},
            source="alt-agi:lab-knowledge",
            source_reference=query_ref("lab/knowledge", {}),
            derived_from=[str(data.get("version"))] if data.get("version") else [],
        ),
    )


@mcp.tool(description="Strategy Lab ideas, oldest update first, optionally of one state (read-only).")
@_compact_result
async def list_lab_ideas(
    ctx: Context, state: StateName | None = None, limit: int = Field(default=20, ge=1, le=100)
) -> dict[str, Any]:
    params = {"state": state, "limit": str(limit)}
    data = await _call(ctx, "GET", "/v1/lab/ideas", params=params)
    ideas = data.get("ideas") or []
    return await _record(
        ctx,
        {"ideas": ideas, "count": len(ideas)},
        ReadEvidence(
            "list_lab_ideas",
            {"state": state, "limit": limit},
            source="alt-agi:lab-ideas",
            source_reference=query_ref("lab/ideas", params),
            derived_from=[i["idea_id"] for i in ideas],
        ),
    )


@mcp.tool(description="One Strategy Lab idea: its intake, state, research report, approved spec and trials.")
@_compact_result
async def get_lab_idea(ctx: Context, idea_id: str = IDEA_ID) -> dict[str, Any]:
    data = await _call(ctx, "GET", f"/v1/lab/ideas/{idea_id}")
    return await _record(
        ctx,
        data,
        ReadEvidence(
            "get_lab_idea",
            {"idea_id": idea_id},
            source="alt-agi:lab-ideas",
            source_reference=query_ref(f"lab/ideas/{idea_id}", {}),
            derived_from=[idea_id],
        ),
    )


@mcp.tool(description="Ideas whose current state @quant has not reported in #lab yet (read-only).")
@_compact_result
async def list_lab_pending_reports(ctx: Context) -> dict[str, Any]:
    data = await _call(ctx, "GET", "/v1/lab/reports/pending")
    ideas = data.get("ideas") or []
    return await _record(
        ctx,
        {"ideas": ideas, "count": len(ideas)},
        ReadEvidence(
            "list_lab_pending_reports",
            {},
            source="alt-agi:lab-ideas",
            source_reference=query_ref("lab/reports/pending", {}),
            derived_from=[i["idea_id"] for i in ideas],
        ),
    )


@mcp.tool(
    description=(
        "Save the owner's idea from this #lab thread as a precise LabIdea (universe, cadence, entries, exits, "
        "risk, goal; owner_words quoted, never invented) and send it to research. Only inside this chat's "
        "strategy-intake run. Ask until every field is the owner's answer."
    )
)
@_refusals_as_tool_errors
async def lab_save_idea(ctx: Context, idea: LabIdea) -> dict[str, Any]:
    writable_run("lab_save_idea")
    return await _call(ctx, "POST", "/v1/lab/ideas", body=idea.model_dump(mode="json", exclude_none=True))


@mcp.tool(
    description="The owner refined an idea after feedback: replace its intake and send it back to research "
    "(strategy-intake run only)."
)
@_refusals_as_tool_errors
async def lab_refine_idea(ctx: Context, idea: LabIdea, idea_id: str = IDEA_ID) -> dict[str, Any]:
    writable_run("lab_refine_idea")
    return await _call(ctx, "PUT", f"/v1/lab/ideas/{idea_id}", body=idea.model_dump(mode="json", exclude_none=True))


@mcp.tool(
    description=(
        "Publish the research report on a RESEARCHING idea (strategy-research run only): the matching findings "
        "with their do_not_retry entries quoted exactly, the cost check from the published cost model "
        "(annual_cost_pct = turnover_per_year x cost_bps_per_side / 100), data availability, published evidence "
        "with sources and a verdict promising | doubtful | already_failed | infeasible with reasons. Cite the "
        "current knowledge version."
    )
)
@_refusals_as_tool_errors
async def lab_publish_research(ctx: Context, report: LabResearchReport) -> dict[str, Any]:
    writable_run("lab_publish_research")
    body = report.model_dump(mode="json", exclude_none=True)
    return await _call(ctx, "POST", f"/v1/lab/ideas/{report.idea_id}/research", body=body)


@mcp.tool(
    description=(
        "Submit the idea's StrategySpec for the owner's approval (strategy-spec run only). This call is shown "
        "to the owner in the thread and runs only if they approve it; once it runs the spec is approved, "
        "frozen and counted as a trial, and codegen starts. Pass rule: template beat-cash-v1, overrides may "
        "only tighten. At least two test vectors."
    )
)
@_refusals_as_tool_errors
async def lab_submit_spec(ctx: Context, spec: StrategySpec) -> dict[str, Any]:
    writable_run("lab_submit_spec")
    return await _call(ctx, "POST", f"/v1/lab/ideas/{spec.source.idea_id}/spec", body=spec.document())


@mcp.tool(description="Record that you posted this idea's current state in #lab (strategy-report run only).")
@_refusals_as_tool_errors
async def lab_report(
    ctx: Context, state: StateName, summary: str = Field(min_length=1, max_length=3000), idea_id: str = IDEA_ID
) -> dict[str, Any]:
    writable_run("lab_report")
    return await _call(ctx, "POST", f"/v1/lab/ideas/{idea_id}/reported", body={"state": state, "summary": summary})
