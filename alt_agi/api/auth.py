"""Bearer-token authentication with scoped tokens.

Scopes are hierarchical — ``admin`` ⊇ ``write`` ⊇ ``read``.

Token sources
-------------
- ``ALT_AGI_API_TOKENS`` (preferred): JSON list of
  ``{"name": "orb-worker", "token_sha256": "<hex>", "scopes": ["read"]}``
  (``"token": "<plaintext>"`` is accepted instead of ``token_sha256``).
- ``ALT_AGI_API_TOKEN`` (legacy): one shared token with full ``admin`` access.
  Still honoured; a deprecation warning is logged at startup.

Comparison is constant-time: the presented token is SHA-256 hashed and compared
with ``hmac.compare_digest`` against every configured digest (no early exit).

Endpoint → scope policy (``required_scope``) lives here, centrally, so route
modules only need ``Depends(require_token)``:

- admin: POST /v1/db/{purge,checkpoint,backup}, /v1/quarantine/*,
  /v1/pipeline/trigger, /v1/risk/{halt,reinstate}, /v1/import/*, POST /v1/agent/runs, and reads of
  the admin audit log / backup listing.
- read:  every GET/HEAD, plus POST /v1/analytics/* — analytics endpoints are
  pure computations over the request body (no persistence, no side effects),
  so a read-only dashboard or worker may call them. Their only cost is CPU,
  which is handled by the rate limiter on the heavy endpoint.
- write: every other mutating request (POST /v1/intelligence, /v1/snapshots,
  /v1/experiments, ...).
- /mcp (MCP streamable HTTP, served only when ``settings.mcp_enabled``): authenticated
  by ``alt_agi.mcp_server.asgi.McpEndpoint`` (not ``require_token``) — read scope to
  connect; each tool forwards the same token to the REST API, so write tools need write
  scope and agent principals are bound by api/provenance.py. Rate limited per
  principal (``ALT_AGI_RATE_LIMIT_MCP``).

The resolved ``Principal`` is attached to ``request.state.principal``. Admin
requests (allowed or denied) are flagged on ``request.state.admin_audit`` and
persisted by ``alt_agi.api.audit.AdminAuditMiddleware``.

In ``test``/``fixture`` environments auth is skipped (anonymous admin principal),
preserving the behaviour the test-suite relies on.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from fastapi import HTTPException, Request

from alt_agi.config import KNOWN_DEFAULT_TOKENS, settings

logger = logging.getLogger(__name__)

SCOPES = ("read", "write", "admin")
_RANK = {s: i for i, s in enumerate(SCOPES)}

LEGACY_PRINCIPAL = "legacy-api-token"


@dataclass(frozen=True)
class Principal:
    name: str
    scopes: frozenset[str]
    authenticated: bool = True

    def has(self, scope: str) -> bool:
        need = _RANK[scope]
        return any(_RANK[s] >= need for s in self.scopes)


@dataclass(frozen=True)
class _TokenEntry:
    name: str
    digest: bytes
    scopes: frozenset[str]


class TokenConfigError(ValueError):
    pass


def _sha256(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


@lru_cache(maxsize=8)
def _parse_tokens(raw_tokens: str, legacy: str) -> tuple[_TokenEntry, ...]:
    entries: list[_TokenEntry] = []
    names: set[str] = set()
    if raw_tokens.strip():
        try:
            data = json.loads(raw_tokens)
        except ValueError as exc:
            raise TokenConfigError(f"ALT_AGI_API_TOKENS is not valid JSON: {exc.msg}") from None
        if not isinstance(data, list):
            raise TokenConfigError("ALT_AGI_API_TOKENS must be a JSON list")
        for i, item in enumerate(data):
            if not isinstance(item, dict):
                raise TokenConfigError(f"ALT_AGI_API_TOKENS[{i}] must be an object")
            name = str(item.get("name") or "").strip()
            if not name:
                raise TokenConfigError(f"ALT_AGI_API_TOKENS[{i}] is missing 'name'")
            if name in names or name == LEGACY_PRINCIPAL:
                raise TokenConfigError(f"ALT_AGI_API_TOKENS: duplicate/reserved name '{name}'")
            names.add(name)
            scopes = item.get("scopes")
            if not isinstance(scopes, list) or not scopes or any(s not in _RANK for s in scopes):
                raise TokenConfigError(
                    f"ALT_AGI_API_TOKENS['{name}'].scopes must be a non-empty subset of {list(SCOPES)}"
                )
            has_plain, has_hash = "token" in item, "token_sha256" in item
            if has_plain == has_hash:
                raise TokenConfigError(
                    f"ALT_AGI_API_TOKENS['{name}'] needs exactly one of 'token' or 'token_sha256'"
                )
            if has_plain:
                tok = str(item["token"])
                if len(tok) < 16:
                    raise TokenConfigError(f"ALT_AGI_API_TOKENS['{name}'].token must be >= 16 chars")
                digest = _sha256(tok)
            else:
                try:
                    digest = bytes.fromhex(str(item["token_sha256"]).strip().lower())
                except ValueError:
                    raise TokenConfigError(
                        f"ALT_AGI_API_TOKENS['{name}'].token_sha256 is not hex"
                    ) from None
                if len(digest) != 32:
                    raise TokenConfigError(
                        f"ALT_AGI_API_TOKENS['{name}'].token_sha256 must be 64 hex chars"
                    )
            entries.append(_TokenEntry(name, digest, frozenset(scopes)))
    if legacy:
        entries.append(_TokenEntry(LEGACY_PRINCIPAL, _sha256(legacy), frozenset({"admin"})))
    return tuple(entries)


def configured_tokens() -> tuple[_TokenEntry, ...]:
    return _parse_tokens(settings.API_TOKENS, settings.API_TOKEN)


def known_default_tokens_in_use() -> list[str]:
    """Names of configured principals whose token is a known/default value."""
    bad_digests = {_sha256(t) for t in KNOWN_DEFAULT_TOKENS}
    return [e.name for e in configured_tokens() if e.digest in bad_digests]


def authenticate(token: str) -> Principal | None:
    presented = _sha256(token)
    match: _TokenEntry | None = None
    for entry in configured_tokens():
        # Evaluate every entry — no early exit — to keep timing independent of position.
        if hmac.compare_digest(presented, entry.digest) and match is None:
            match = entry
    if match is None:
        return None
    return Principal(match.name, match.scopes)


_ADMIN_POST_EXACT = {
    "/v1/db/purge",
    "/v1/db/checkpoint",
    "/v1/db/backup",
    "/v1/pipeline/trigger",
    "/v1/risk/halt",
    "/v1/risk/reinstate",
    "/v1/agent/runs",   # starts an LLM agent run (spends budget; agent must not self-spawn)
}
_ADMIN_POST_PREFIX = ("/v1/quarantine/", "/v1/import/")
_ADMIN_GET_PREFIX = ("/v1/audit/", "/v1/db/backups")
_READ_POST_PREFIX = ("/v1/analytics/",)


def required_scope(method: str, path: str) -> str:
    method = method.upper()
    path = path.rstrip("/") or "/"
    if method in ("GET", "HEAD", "OPTIONS"):
        if path.startswith(_ADMIN_GET_PREFIX):
            return "admin"
        return "read"
    if path in _ADMIN_POST_EXACT or path.startswith(_ADMIN_POST_PREFIX):
        return "admin"
    if path.startswith(_READ_POST_PREFIX):
        return "read"
    return "write"


_ANONYMOUS_TEST = Principal("anonymous-test", frozenset({"admin"}), authenticated=False)


def resolve_principal(request: Request) -> Principal:
    """Authenticate the request (cached on request.state). Raises 401/503."""
    cached = getattr(request.state, "principal", None)
    if isinstance(cached, Principal):
        return cached
    if not settings.require_auth:
        request.state.principal = _ANONYMOUS_TEST
        return _ANONYMOUS_TEST
    if not configured_tokens():
        raise HTTPException(status_code=503, detail="API tokens not configured")
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer ") or len(auth) <= 7:
        raise HTTPException(status_code=401, detail="Unauthorized",
                            headers={"WWW-Authenticate": "Bearer"})
    principal = authenticate(auth[7:])
    if principal is None:
        raise HTTPException(status_code=401, detail="Unauthorized",
                            headers={"WWW-Authenticate": "Bearer"})
    request.state.principal = principal
    return principal


async def _audit_params(request: Request) -> dict[str, Any]:
    params: dict[str, Any] = {"query": dict(request.query_params)}
    try:
        body = await request.body()
    except Exception:
        body = b""
    if body:
        try:
            params["body"] = json.loads(body)
        except ValueError:
            params["body_bytes"] = len(body)
    return params


def _enforce(request: Request, principal: Principal, scope: str) -> None:
    if not principal.has(scope):
        raise HTTPException(
            status_code=403,
            detail={"error": "INSUFFICIENT_SCOPE", "required_scope": scope,
                    "principal": principal.name},
        )


async def require_token(request: Request) -> Principal:
    """Authenticate and enforce the scope required by the central policy."""
    scope = required_scope(request.method, request.url.path)
    if scope == "admin":
        request.state.admin_audit = {"params": await _audit_params(request), "actor": "unknown",
                                     "authenticated": False}
    principal = resolve_principal(request)
    if scope == "admin":
        request.state.admin_audit.update(actor=principal.name, authenticated=principal.authenticated)
    _enforce(request, principal, scope)
    return principal


def require_scope(scope: str):
    """Explicit per-route scope (in addition to the central policy)."""
    if scope not in _RANK:
        raise ValueError(scope)

    async def _dep(request: Request) -> Principal:
        principal = await require_token(request)
        _enforce(request, principal, scope)
        return principal

    return _dep
