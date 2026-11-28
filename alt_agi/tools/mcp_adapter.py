"""MCP adapter — thin bridge from MCP tool calls to the Intelligence API.

Delegates all business logic to the Intelligence API HTTP endpoints.
The Intelligence API must not depend on the MCP server being operational.
No broker orders, arbitrary shell execution, or deployment capabilities exposed.

Usage:
    python -m alt_agi.tools.mcp_adapter

Requires: mcp package (pip install mcp)
"""
from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

try:
    from mcp.server import Server
    from mcp.server.stdio import stdio_server
    from mcp.types import Tool, TextContent
    _MCP_AVAILABLE = True
except ImportError:
    _MCP_AVAILABLE = False

from alt_agi.client import IntelligenceClient


def _client() -> IntelligenceClient:
    return IntelligenceClient()


_TOOLS = [
    {
        "name": "get_snapshot",
        "description": "Retrieve a source snapshot by ID from the intelligence store.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "snapshot_id": {"type": "string", "description": "Snapshot identifier"}
            },
            "required": ["snapshot_id"],
        },
    },
    {
        "name": "list_snapshots",
        "description": "List source snapshots with optional filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "snapshot_type": {"type": "string"},
                "session_date": {"type": "string", "description": "YYYY-MM-DD"},
                "source_type": {"type": "string"},
            },
        },
    },
    {
        "name": "get_intelligence",
        "description": "Retrieve an intelligence record by ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "intelligence_id": {"type": "string"}
            },
            "required": ["intelligence_id"],
        },
    },
    {
        "name": "list_intelligence",
        "description": "List intelligence records with optional filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill_name": {"type": "string"},
                "session_date": {"type": "string"},
                "strategy_id": {"type": "string"},
                "typed_output_type": {"type": "string"},
                "exclude_expired": {"type": "boolean"},
            },
        },
    },
    {
        "name": "run_market_analytics",
        "description": "Run deterministic market analytics on supplied observations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "spy_returns": {"type": "array", "items": {"type": "number"}},
                "qqq_returns": {"type": "array", "items": {"type": "number"}},
                "advance": {"type": "integer"},
                "decline": {"type": "integer"},
                "or_open": {"type": "number"},
                "prev_close": {"type": "number"},
            },
        },
    },
    {
        "name": "run_ranking",
        "description": "Rank strategy candidates deterministically.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "candidates": {
                    "type": "array",
                    "items": {"type": "object"},
                },
                "weights": {"type": "object"},
            },
            "required": ["candidates"],
        },
    },
    {
        "name": "run_performance_analytics",
        "description": "Compute performance statistics from closed trade records.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "trades": {"type": "array", "items": {"type": "object"}},
                "equity_curve": {"type": "array", "items": {"type": "number"}},
                "equity_start": {"type": "number"},
                "equity_end": {"type": "number"},
            },
        },
    },
    {
        "name": "get_experiment",
        "description": "Retrieve an experiment specification and its results.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "experiment_id": {"type": "string"}
            },
            "required": ["experiment_id"],
        },
    },
]


async def _dispatch(tool_name: str, arguments: dict[str, Any]) -> str:
    client = _client()
    if tool_name == "get_snapshot":
        result = await client.get_snapshot(arguments["snapshot_id"])
    elif tool_name == "list_snapshots":
        import httpx
        async with httpx.AsyncClient(timeout=10) as hc:
            resp = await hc.get(
                f"{client._base}/v1/snapshots",
                params={k: v for k, v in arguments.items() if v is not None},
                headers=client._headers(),
            )
            result = resp.json()
    elif tool_name == "get_intelligence":
        result = await client.list_intelligence(**{})
        result = await client.list_intelligence()
        import httpx
        async with httpx.AsyncClient(timeout=10) as hc:
            resp = await hc.get(
                f"{client._base}/v1/intelligence/{arguments['intelligence_id']}",
                headers=client._headers(),
            )
            result = resp.json()
    elif tool_name == "list_intelligence":
        result = await client.list_intelligence(**arguments)
    elif tool_name == "run_market_analytics":
        result = await client.run_market_analytics(arguments)
    elif tool_name == "run_ranking":
        result = await client.run_ranking(arguments)
    elif tool_name == "run_performance_analytics":
        result = await client.run_performance(arguments)
    elif tool_name == "get_experiment":
        import httpx
        async with httpx.AsyncClient(timeout=10) as hc:
            resp = await hc.get(
                f"{client._base}/v1/experiments/{arguments['experiment_id']}",
                headers=client._headers(),
            )
            result = resp.json()
    else:
        result = {"error": f"Unknown tool: {tool_name}"}

    return json.dumps(result, default=str, indent=2)


def run_mcp_server():
    if not _MCP_AVAILABLE:
        print("ERROR: mcp package not installed. Run: pip install mcp", file=sys.stderr)
        sys.exit(1)

    server = Server("alt-agi-intelligence")

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return [
            Tool(
                name=t["name"],
                description=t["description"],
                inputSchema=t["inputSchema"],
            )
            for t in _TOOLS
        ]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any] | None) -> list[TextContent]:
        result = await _dispatch(name, arguments or {})
        return [TextContent(type="text", text=result)]

    async def _serve():
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    asyncio.run(_serve())


if __name__ == "__main__":
    run_mcp_server()
