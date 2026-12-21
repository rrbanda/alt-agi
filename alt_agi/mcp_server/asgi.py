"""ASGI entry for the MCP server at /mcp: bearer auth in front of the streamable HTTP transport.

- 404 unless ``settings.mcp_enabled`` (ALT_AGI_MCP_ENABLED, or derived from AGENT_URL).
- The connecting principal must hold a valid alt-agi token (read scope or higher). The
  same token is forwarded by each tool to the REST API, so write tools additionally need
  the write scope and agent principals are subject to api/provenance.py.
- In production only agent principals (ALT_AGI_AGENT_PRINCIPALS), the office's @chief
  (ALT_AGI_CHIEF_PRINCIPALS: its own office runs, spec 0009), the chat readers
  (ALT_AGI_CHAT_READER_PRINCIPALS: @chief's / @product's read-only chat, no run, spec 0011) and HolmesGPT
  (ALT_AGI_HOLMESGPT_PRINCIPALS: two ops read tools, ``core._ROLE_TOOLS``) may connect: /mcp is the
  agent tier's interface, every other consumer uses the REST API (403 otherwise).
- Per-principal rate limit ``ALT_AGI_RATE_LIMIT_MCP`` (429 + Retry-After).
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

from alt_agi.api import ratelimit
from alt_agi.api.auth import authenticate, configured_tokens
from alt_agi.services.provenance import is_agent_principal
from alt_agi.config import settings
from alt_agi.config.roles import Role, role_registry
from alt_agi.mcp_server.core import HTTP_TRANSPORT_OPTIONS
from alt_agi.mcp_server.server import mcp


async def _reject(send, status: int, message: str, retry_after: int | None = None) -> None:
    body = json.dumps({"detail": message}).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    if status == 401:
        headers.append((b"www-authenticate", b"Bearer"))
    if retry_after is not None:
        headers.append((b"retry-after", str(retry_after).encode()))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


_OK = (200, "")


def _bearer(scope) -> str | None:
    """The token of an ``Authorization: Bearer <token>`` header, or None."""
    for header, value in scope.get("headers", []):
        if header == b"authorization":
            auth = value.decode("latin-1")
            return auth[7:] if auth.startswith("Bearer ") and len(auth) > 7 else None
    return None


def _authorize(scope) -> tuple[str | None, tuple[int, str]]:
    """(rate-limit key, _OK) when the caller may connect, else (None, (status, message))."""
    if not settings.require_auth:
        return (scope.get("client") or ("unknown",))[0], _OK
    if not configured_tokens():
        return None, (503, "API tokens not configured")
    token = _bearer(scope)
    principal = authenticate(token) if token else None
    if principal is None:
        return None, (401, "Unauthorized")
    if not principal.has("read"):
        return None, (403, "INSUFFICIENT_SCOPE")
    if settings.ENVIRONMENT == "production" and not _mcp_principal(principal.name):
        return None, (
            403,
            "AGENT_PRINCIPAL_REQUIRED: /mcp is reserved for agent, chief, chat reader and HolmesGPT principals",
        )
    return principal.name, _OK


_MCP_ROLES = (Role.CHIEF, Role.CHAT_READER, Role.HOLMESGPT)


def _mcp_principal(name: str) -> bool:
    """May connect to /mcp in production: agent, chief, chat reader and HolmesGPT principals."""
    registry = role_registry()
    return is_agent_principal(name) or any(registry.has(name, role) for role in _MCP_ROLES)


class McpEndpoint:
    """ASGI app mounted as a Starlette Route at /mcp (all methods)."""

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        if not settings.mcp_enabled:
            await _reject(send, 404, "Not Found")
            return
        limit_key, rejection = _authorize(scope)
        if limit_key is None:
            await _reject(send, *rejection)
            return
        retry_after = ratelimit.hit("mcp", settings.RATE_LIMIT_MCP, limit_key)
        if retry_after is not None:
            await _reject(send, 429, "RATE_LIMITED: MCP request limit reached; retry later", retry_after=retry_after)
            return
        await mcp.session_manager.handle_request(scope, receive, send)


@asynccontextmanager
async def mcp_lifespan():
    """Run the transport's task group for the app's lifetime.

    The SDK's session manager can be run only once per instance; streamable_http_app() builds
    a fresh one each call, so every lifespan (restarts in tests, reloads) gets its own.
    """
    mcp.streamable_http_app(**HTTP_TRANSPORT_OPTIONS)
    async with mcp.session_manager.run():
        yield
