"""Bearer-token authentication with scoped tokens.

Scopes are hierarchical — ``admin`` ⊇ ``write`` ⊇ ``read``.

Token sources
-------------
- ``ALT_AGI_API_TOKENS`` (preferred): JSON list of
  ``{"name": "orb-worker", "token_sha256": "<hex>", "scopes": ["read"],
  "environments": ["paper"]}``
  (``"token": "<plaintext>"`` is accepted instead of ``token_sha256``).
  ``environments`` is optional: absent → unrestricted (backward compatible); a
  non-empty list of environment names (``paper``, ``live``, ...) restricts which
  account environments the principal may read or write (see "Environment access").
- ``ALT_AGI_API_TOKEN`` (legacy): one shared token with full ``admin`` access.
  Still honoured; a deprecation warning is logged at startup.

Comparison is constant-time: the presented token is SHA-256 hashed and compared
with ``hmac.compare_digest`` against every configured digest (no early exit).

Endpoint → scope policy (``required_scope``) lives here, centrally, so route
modules only need ``Depends(require_token)``:

- admin: POST /v1/db/{purge,checkpoint,backup}, /v1/quarantine/*,
  /v1/pipeline/trigger, /v1/risk/{halt,reinstate}, /v1/import/*, POST /v1/agent/runs,
  POST /v1/agent/findings/{id}/review, POST /v1/experiments/{id}/promotion, and reads of
  the admin audit log / backup listing.
- write (+ endpoint check: ISSUE_FILER_PRINCIPALS or admin, audited explicitly):
  POST /v1/agent/findings/{id}/issue-filed and /issue-state.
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

Environment access (principals with an ``environments`` list)
-------------------------------------------------------------
- A request whose ``environment`` query parameter names an environment outside the
  list → 403 ``ENVIRONMENT_FORBIDDEN`` (central check in ``require_token``; endpoints
  whose ``environment`` defaults to ``paper`` call ``enforce_environment`` explicitly).
  ``environment=public`` is always allowed; an omitted environment already returns
  PUBLIC_OBSERVATION only.
- ``exclude_fixtures=false`` without an ``environment`` → 403 (it would span every
  environment's research rows).
- By-id reads (GET /v1/intelligence/{id}, /v1/snapshots/{id}) and writes
  (POST /v1/intelligence, /v1/snapshots) are checked against the record's
  environment: PUBLIC_OBSERVATION is always allowed, any other record needs its
  environment in the list — so LIVE_ACTUAL is never returned to a principal whose
  list excludes ``live``.
- Principals without a list (and the legacy token) are unrestricted. Recommended:
  ``hermes`` → ``["paper"]``, ``alt-ui`` → ``["paper"]``.

Role principals (confinement)
-----------------------------
Principals named in ``EXPERIMENT_RUNNER_PRINCIPALS``, ``EXPERIMENT_PROMOTER_PRINCIPALS``,
``ISSUE_FILER_PRINCIPALS`` or ``MONITORING_PRINCIPALS`` (Alertmanager webhook + /metrics
scrape) are automation identities. Whatever their scopes, they
may call only their role's (method, path) allow-list (``ROLE_ALLOWLISTS``); any other
request → 403 ``ROLE_PRINCIPAL_FORBIDDEN``. A leaked runner token therefore cannot post
CANDIDATES snapshots, read intelligence or create experiments.

In ``test``/``fixture`` environments auth is skipped (anonymous admin principal),
preserving the behaviour the test-suite relies on.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from fastapi import HTTPException, Request

from alt_agi.config import KNOWN_DEFAULT_TOKENS, settings

logger = logging.getLogger(__name__)

SCOPES = ("read", "write", "admin")
_RANK = {s: i for i, s in enumerate(SCOPES)}

LEGACY_PRINCIPAL = "legacy-api-token"


PUBLIC_ENVIRONMENT = "public"


@dataclass(frozen=True)
class Principal:
    name: str
    scopes: frozenset[str]
    authenticated: bool = True
    # None → unrestricted; otherwise the account environments this principal may access.
    environments: frozenset[str] | None = None

    def has(self, scope: str) -> bool:
        need = _RANK[scope]
        return any(_RANK[s] >= need for s in self.scopes)

    def can_access_environment(self, environment: str | None) -> bool:
        if self.environments is None or not environment or environment == PUBLIC_ENVIRONMENT:
            return True
        return environment in self.environments

    def can_access_record(self, source_type: str | None, environment: str | None) -> bool:
        """PUBLIC_OBSERVATION always; any other record needs its environment allowed."""
        if self.environments is None or source_type == "PUBLIC_OBSERVATION":
            return True
        return bool(environment) and environment in self.environments


@dataclass(frozen=True)
class _TokenEntry:
    name: str
    digest: bytes
    scopes: frozenset[str]
    environments: frozenset[str] | None = None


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
            envs = item.get("environments")
            if envs is not None:
                if (not isinstance(envs, list) or not envs
                        or any(not isinstance(e, str) or not e.strip() for e in envs)):
                    raise TokenConfigError(
                        f"ALT_AGI_API_TOKENS['{name}'].environments must be a non-empty list of "
                        "environment names (e.g. [\"paper\"])"
                    )
                envs = frozenset(e.strip() for e in envs)
            entries.append(_TokenEntry(name, digest, frozenset(scopes), envs))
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
    return Principal(match.name, match.scopes, environments=match.environments)


_ADMIN_POST_EXACT = {
    "/v1/db/purge",
    "/v1/db/checkpoint",
    "/v1/db/backup",
    "/v1/pipeline/trigger",
    "/v1/risk/halt",
    "/v1/risk/reinstate",
    "/v1/agent/runs",   # starts an LLM agent run (spends budget; agent must not self-spawn)
}
_ADMIN_POST_PREFIX = ("/v1/quarantine/", "/v1/import/",
                      "/v1/agent/findings/")   # finding reviews grade the agent: humans only
_ADMIN_GET_PREFIX = ("/v1/audit/", "/v1/db/backups")
# POST /v1/experiments/{id}/promotion — admin override (REJECTED). The runner and promoter
# endpoints (/catalog, /claim, /runner-*, /promotion-pr, /promotion-status) are write scope
# plus a named-principal check in api/experiments.py.
_ADMIN_POST_PATTERN = re.compile(r"^/v1/experiments/[^/]+/promotion$")
# Issue-filer callbacks: write scope at the policy layer; the endpoint additionally
# requires an ISSUE_FILER_PRINCIPALS name or admin (never an agent) and audits the call.
_ISSUE_FILER_SUFFIX = ("/issue-filed", "/issue-state")
_READ_POST_PREFIX = ("/v1/analytics/",)
# Worker alerts: read scope at the policy layer (orb-worker is read-only in most
# deployments); the endpoint requires a WORKER_ALERT_PRINCIPALS name — the real gate.
_READ_POST_EXACT = {"/v1/ops/alerts/worker"}


def required_scope(method: str, path: str) -> str:
    method = method.upper()
    path = path.rstrip("/") or "/"
    if method in ("GET", "HEAD", "OPTIONS"):
        if path.startswith(_ADMIN_GET_PREFIX):
            return "admin"
        return "read"
    if path.startswith("/v1/agent/findings/") and path.endswith(_ISSUE_FILER_SUFFIX):
        return "write"
    if (path in _ADMIN_POST_EXACT or path.startswith(_ADMIN_POST_PREFIX)
            or (method == "POST" and _ADMIN_POST_PATTERN.match(path))):
        return "admin"
    if path.startswith(_READ_POST_PREFIX) or path in _READ_POST_EXACT:
        return "read"
    return "write"


def _names(raw: str | None) -> frozenset[str]:
    return frozenset(p.strip() for p in (raw or "").split(",") if p.strip())


_SEG = r"[^/]+"
# (methods, full-match path regex) per role. HEAD/OPTIONS are treated as GET.
ROLE_ALLOWLISTS: dict[str, tuple[tuple[frozenset[str], re.Pattern[str]], ...]] = {
    "experiment-runner": (
        (frozenset({"PUT"}), re.compile(r"/v1/experiments/catalog")),
        (frozenset({"POST"}), re.compile(r"/v1/experiments/claim")),
        (frozenset({"POST"}), re.compile(rf"/v1/experiments/{_SEG}/runner-(result|failure)")),
        (frozenset({"GET"}), re.compile(r"/v1/experiments(/.*)?")),
        # nightly drift replay of vetoed breakouts (skip-lever counterfactuals)
        (frozenset({"POST"}), re.compile(r"/v1/analytics/levers/skip-replays")),
    ),
    "experiment-promoter": (
        (frozenset({"GET"}), re.compile(rf"/v1/experiments/(promotions|reversals|{_SEG})")),
        # the proof card (JSON / ?format=markdown) is the PR body's evidence section
        (frozenset({"GET"}), re.compile(rf"/v1/experiments/{_SEG}/proof")),
        # lever registry: the nightly lever guard proposes (never merges) a switch-off PR
        # for an active alt-agi lever whose value verdict is HURTS
        (frozenset({"GET"}), re.compile(r"/v1/analytics/levers")),
        # ...and raises an ops alert when it opens one (also needs WORKER_ALERT_PRINCIPALS)
        (frozenset({"POST"}), re.compile(r"/v1/ops/alerts/worker")),
        (frozenset({"POST"}), re.compile(
            rf"/v1/experiments/{_SEG}/(promotion-pr|promotion-status|reversal-pr|reversal-status)")),
    ),
    "issue-filer": (
        (frozenset({"GET"}), re.compile(r"/v1/agent/findings/escalations")),
        # scripts/file_agent_issues.py state sync: list escalated findings, read one
        (frozenset({"GET"}), re.compile(rf"/v1/agent/findings(/{_SEG})?")),
        (frozenset({"POST"}), re.compile(rf"/v1/agent/findings/{_SEG}/(issue-filed|issue-state)")),
    ),
    # Alertmanager webhook receiver + Prometheus scrape (MONITORING_PRINCIPALS).
    "monitoring": (
        (frozenset({"POST"}), re.compile(r"/v1/ops/alerts/webhook")),
        (frozenset({"GET"}), re.compile(r"/metrics")),
    ),
}


def principal_roles(name: str | None) -> frozenset[str]:
    """Confined roles held by ``name`` (from the *_PRINCIPALS settings)."""
    if not name:
        return frozenset()
    roles = []
    if name in _names(settings.EXPERIMENT_RUNNER_PRINCIPALS):
        roles.append("experiment-runner")
    if name in _names(settings.EXPERIMENT_PROMOTER_PRINCIPALS):
        roles.append("experiment-promoter")
    if name in _names(settings.ISSUE_FILER_PRINCIPALS):
        roles.append("issue-filer")
    if name in _names(settings.MONITORING_PRINCIPALS):
        roles.append("monitoring")
    return frozenset(roles)


def role_principal_names() -> frozenset[str]:
    return (_names(settings.EXPERIMENT_RUNNER_PRINCIPALS) | _names(settings.EXPERIMENT_PROMOTER_PRINCIPALS)
            | _names(settings.ISSUE_FILER_PRINCIPALS) | _names(settings.MONITORING_PRINCIPALS))


def require_named_principal(principal: Principal, names: frozenset[str], setting: str) -> None:
    """403 PRINCIPAL_NOT_ALLOWED unless ``principal`` is one of ``names`` (endpoint-level
    check on top of the scope policy). Auth-skipped test/fixture requests pass."""
    if not principal.authenticated:
        return
    if principal.name not in names:
        raise HTTPException(status_code=403, detail={
            "error": "PRINCIPAL_NOT_ALLOWED", "principal": principal.name,
            "detail": f"only principals listed in ALT_AGI_{setting} may call this endpoint"})


def role_allows(roles: frozenset[str], method: str, path: str) -> bool:
    method = method.upper()
    if method in ("HEAD", "OPTIONS"):
        method = "GET"
    path = path.rstrip("/") or "/"
    return any(method in methods and pattern.fullmatch(path)
               for role in roles for methods, pattern in ROLE_ALLOWLISTS.get(role, ()))


def enforce_role_confinement(request: Request, principal: Principal) -> None:
    """403 ROLE_PRINCIPAL_FORBIDDEN when a role principal leaves its allow-list."""
    roles = principal_roles(principal.name) if principal.authenticated else frozenset()
    if roles and not role_allows(roles, request.method, request.url.path):
        raise HTTPException(status_code=403, detail={
            "error": "ROLE_PRINCIPAL_FORBIDDEN", "principal": principal.name,
            "roles": sorted(roles),
            "detail": "this principal may only call its role's endpoints"})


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


def _environment_forbidden(principal: Principal, what: str) -> HTTPException:
    return HTTPException(
        status_code=403,
        detail={"error": "ENVIRONMENT_FORBIDDEN", "principal": principal.name,
                "allowed_environments": sorted(principal.environments or ()),
                "detail": what},
    )


def enforce_environment(principal: Principal | None, environment: str | None) -> None:
    """403 when ``principal`` may not access ``environment`` (requested scope)."""
    if isinstance(principal, Principal) and not principal.can_access_environment(environment):
        raise _environment_forbidden(principal, f"environment {environment!r} is not allowed for this principal")


def enforce_record_access(principal: Principal | None, source_type: str | None,
                          environment: str | None) -> None:
    """403 when ``principal`` may not read/write a record of this source_type/environment."""
    if isinstance(principal, Principal) and not principal.can_access_record(source_type, environment):
        raise _environment_forbidden(
            principal, f"{source_type} record in environment {environment!r} is not allowed for this principal")


def _enforce_environment_query(request: Request, principal: Principal) -> None:
    if principal.environments is None:
        return
    env = request.query_params.get("environment")
    enforce_environment(principal, env)
    if not env and request.query_params.get("exclude_fixtures", "").lower() == "false":
        raise _environment_forbidden(
            principal, "exclude_fixtures=false requires an explicit environment for this principal")


async def require_token(request: Request) -> Principal:
    """Authenticate and enforce the scope required by the central policy."""
    scope = required_scope(request.method, request.url.path)
    if scope == "admin":
        request.state.admin_audit = {"params": await _audit_params(request), "actor": "unknown",
                                     "authenticated": False}
    principal = resolve_principal(request)
    if scope == "admin":
        request.state.admin_audit.update(actor=principal.name, authenticated=principal.authenticated)
    enforce_role_confinement(request, principal)
    _enforce(request, principal, scope)
    _enforce_environment_query(request, principal)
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
