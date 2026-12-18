"""Golden: the external interface surface — full OpenAPI schema and the MCP tool
catalogue (names, descriptions, input/output JSON schemas).

Any change to a route, parameter, request/response model, or MCP tool schema shows up
here as a diff. Refactors must leave these byte-identical (plan ground rule 2)."""
from __future__ import annotations

import asyncio

from alt_agi.main import app
from alt_agi.mcp_server.server import TOOL_NAMES, mcp
from tests.golden._golden import assert_golden


def test_openapi_schema_golden():
    app.openapi_schema = None          # rebuild, never a cached copy from another test
    assert_golden("openapi", app.openapi())


def test_mcp_tool_catalogue_golden():
    tools = asyncio.run(mcp.list_tools())
    catalogue = [
        {"name": t.name, "description": t.description, "input_schema": t.inputSchema,
         "output_schema": getattr(t, "outputSchema", None),
         "annotations": t.annotations.model_dump(mode="json", exclude_none=True) if t.annotations else None}
        for t in sorted(tools, key=lambda t: t.name)
    ]
    assert_golden("mcp_tools", {"TOOL_NAMES": list(TOOL_NAMES), "tools": catalogue})
