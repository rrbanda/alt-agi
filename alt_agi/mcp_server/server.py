"""alt-agi MCP server — the agent tier's only interface to alt-agi.

Why typed MCP tools instead of terminal + httpx:
  * every call is schema-checked (typed inputs here, the REST validators behind them);
  * the API token never enters the model's context or LLM-written code — Hermes holds it
    in its MCP connection config and alt-agi forwards it per call;
  * provenance is not the model's job: write tools stamp ``producer_run_id`` with the
    active alt-agi agent run (agent_tier.service.current_run), which the model can
    neither omit nor forge;
  * the surface is small and closed: no raw SQL, no generic HTTP tool, no operational
    (order-path) typed outputs;
  * evidence is not the model's to write: during an active run every read tool call is
    recorded in the run's evidence ledger under a server-minted id (``evidence_id`` in
    the tool result). Publish tools cite those ids only; the stored record's
    ``evidence[]`` is rendered by the server from the ledger (agent_tier/evidence/).

Transport: streamable HTTP, mounted in the alt-agi process at ``/mcp`` (stateless, JSON
responses). Hermes connects to ``url``-based MCP servers over Streamable HTTP by
default (Hermes docs, reference/mcp-config-reference.md: "Streamable HTTP: the default
for url-based servers"). stdio would require installing alt-agi inside the stock Hermes
image, so it is not used.

Each tool is a thin wrapper: it collects its typed arguments into a request object and
delegates the domain decisions (scope stamping, evidence recording and rendering,
data-scope, explanation coverage, payload trimming, read-only-run refusal) to the agent
tier (agent_tier/scope.py, publishing.py, read_evidence.py, read_views.py,
read_queries.py). Modules: ``core`` (MCPServer instance + plumbing), ``models`` (typed
inputs / outputs), ``read_tools``, ``research_tools`` and ``write_tools`` (registered in that order). REST calls
run in-process via ASGI with the caller's bearer token, so auth scopes, validation,
isolation and provenance rules are exactly the REST ones.
"""

from __future__ import annotations

# Tool modules register on ``mcp`` at import, reads first (the catalogue order).
from alt_agi.agent_tier.read_views import (
    mark_after_session,
    summarize_experiment,
    summarize_intelligence,
    summarize_snapshot,
    summarize_typed_output,
    trim_daily_bars,
    trim_news,
)
from alt_agi.mcp_server import lab_tools, pot_tools, read_tools, research_tools, write_tools
from alt_agi.mcp_server.core import INSTRUCTIONS, compact_json, mcp

TOOL_NAMES = (
    "get_session_summary",
    "list_intelligence",
    "get_intelligence",
    "list_snapshots",
    "get_snapshot",
    "get_performance",
    "get_execution_analytics",
    "get_portfolio_analytics",
    "list_experiments",
    "get_experiment",
    "get_experiment_catalog",
    "get_experiment_proof",
    "get_market_data",
    "calc",
    "publish_advisory_analysis",
    "publish_session_debrief",
    "publish_execution_analysis",
    "create_experiment",
    "publish_experiment_result",
    "report_no_op",
    "report_capability_gap",
    "get_intelligence_gate_value",
    "get_lever_registry",
    "get_ops_status",
    "get_product_signals",
    "list_product_proposals",
    "get_briefing",
    "get_role_scorecards",
    "get_profile",
    "get_strategy",
    "get_my_pots",
    "get_approach_menu",
    "check_decision",
    "get_pot_reviews",
    "get_habits",
    "list_my_changes",
    "get_person_overview",
    "begin_run",
    "end_run",
    "create_pot",
    "change_profile",
    "change_holdings",
    "change_idea",
    "record_decision",
    "record_note",
    "confirm_rules",
    "undo_change",
    "get_lab_knowledge",
    "list_lab_ideas",
    "get_lab_idea",
    "list_lab_pending_reports",
    "lab_save_idea",
    "lab_refine_idea",
    "lab_publish_research",
    "lab_submit_spec",
    "lab_report",
)

# Pot changes a person makes in chat (mcp_server/pot_tools.py): only the chat principal's Hermes
# servers carry them — explicit tier behind the untrusted (approval) server, implicit tier on the
# trusted journal server. The cron / API-server servers never do.
CHAT_EXPLICIT_TOOLS = ("create_pot", "change_profile", "change_holdings", "change_idea", "lab_submit_spec")
CHAT_IMPLICIT_TOOLS = (
    "record_decision",
    "record_note",
    "confirm_rules",
    "undo_change",
    "lab_save_idea",
    "lab_refine_idea",
)
CHAT_ONLY_TOOLS = CHAT_EXPLICIT_TOOLS + CHAT_IMPLICIT_TOOLS

__all__ = [
    "CHAT_EXPLICIT_TOOLS",
    "CHAT_IMPLICIT_TOOLS",
    "CHAT_ONLY_TOOLS",
    "INSTRUCTIONS",
    "TOOL_NAMES",
    "compact_json",
    "lab_tools",
    "mark_after_session",
    "mcp",
    "pot_tools",
    "read_tools",
    "research_tools",
    "summarize_experiment",
    "summarize_intelligence",
    "summarize_snapshot",
    "summarize_typed_output",
    "trim_daily_bars",
    "trim_news",
    "write_tools",
]
