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
- read (+ endpoint check: RUN_READER_PRINCIPALS only, admins included get 403):
  PUT /v1/profiles/{id}/channel — the alt-infra bridge records a pot's chat channel.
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
CANDIDATES snapshots, read intelligence or create experiments. ``HOLMESGPT_PRINCIPALS``
(alt-infra's HolmesGPT) and ``RUN_READER_PRINCIPALS`` are read-only confined roles.

Read-only principal (@chief, ``CHIEF_PRINCIPALS``): reads every GET route (environment rules
apply) and the pure analytics POSTs; anything else → 403 ``READ_ONLY_PRINCIPAL`` whatever its
scopes (``enforce_read_only``) — except exactly ``POST /v1/intelligence`` while it holds the
active office run it began (spec 0009; ``office_write_allowed``): its read token passes both the
read-only and the scope check there, and provenance (rules 1 to 7) holds the write to that run.
Chat readers (``CHAT_READER_PRINCIPALS``, spec 0011: @chief's / @product's chat identities) are
read-only the same way, with no office write: they never hold a run.

In ``test``/``fixture`` environments auth is skipped (anonymous admin principal),
preserving the behaviour the test-suite relies on.
"""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import Request

from alt_agi.config.roles import Role, role_registry
from alt_agi.contracts.errors import Forbidden
from alt_agi.services.principals import (  # re-exported: back-compat for callers/tests
    _RANK,
    ANONYMOUS_TEST_PRINCIPAL,
    BEARER_CHALLENGE,
    LEGACY_PRINCIPAL,
    PUBLIC_ENVIRONMENT,
    SCOPES,
    Principal,
    TokenConfigError,
    _parse_tokens,
    _sha256,
    _TokenEntry,
    authenticate,
    configured_tokens,
    enforce_environment,
    enforce_record_access,
    environment_forbidden,
    known_default_tokens_in_use,
    principal_roles,
    require_named_principal,
    resolve_bearer_token,
    role_principal_names,
)

__all__ = [
    "LEGACY_PRINCIPAL",
    "PUBLIC_ENVIRONMENT",
    "SCOPES",
    "Principal",
    "TokenConfigError",
    "_TokenEntry",
    "_parse_tokens",
    "_sha256",
    "authenticate",
    "configured_tokens",
    "enforce_environment",
    "enforce_record_access",
    "known_default_tokens_in_use",
    "principal_roles",
    "require_named_principal",
    "require_scope",
    "require_token",
    "required_scope",
    "resolve_principal",
    "role_allows",
    "role_principal_names",
]

_ADMIN_POST_EXACT = {
    "/v1/db/purge",
    "/v1/db/checkpoint",
    "/v1/db/backup",
    "/v1/pipeline/trigger",
    "/v1/risk/halt",
    "/v1/risk/reinstate",
    "/v1/agent/runs",  # starts an LLM agent run (spends budget; agent must not self-spawn)
}
_ADMIN_POST_PREFIX = (
    "/v1/quarantine/",
    "/v1/import/",
    "/v1/agent/findings/",
)  # finding reviews grade the agent: humans only
_ADMIN_GET_PREFIX = ("/v1/audit/", "/v1/db/backups")
# POST /v1/experiments/{id}/promotion — admin override (REJECTED). The runner and promoter
# endpoints (/catalog, /claim, /runner-*, /promotion-pr, /promotion-status) are write scope
# plus a named-principal check in api/experiments.py.
_ADMIN_POST_PATTERN = re.compile(r"^/v1/experiments/[^/]+/promotion$|^/v1/profiles/[^/]+/check$")
# Issue-filer callbacks: write scope at the policy layer; the endpoint additionally
# requires an ISSUE_FILER_PRINCIPALS name or admin (never an agent) and audits the call.
_ISSUE_FILER_SUFFIX = ("/issue-filed", "/issue-state")
_READ_POST_PREFIX = ("/v1/analytics/",)
# Worker alerts: read scope at the policy layer (orb-worker is read-only in most
# deployments); the endpoint requires a WORKER_ALERT_PRINCIPALS name — the real gate.
_READ_POST_EXACT = {"/v1/ops/alerts/worker"}
# A pot's chat channel: read scope at the policy layer (the alt-infra bridge is a read-only role
# principal); the endpoint requires a RUN_READER_PRINCIPALS name — the real gate (admins too get 403).
_READ_PUT_PATTERN = re.compile(r"^/v1/profiles/[^/]+/channel$")


def required_scope(method: str, path: str) -> str:
    method = method.upper()
    path = path.rstrip("/") or "/"
    if method in ("GET", "HEAD", "OPTIONS"):
        if path.startswith(_ADMIN_GET_PREFIX):
            return "admin"
        return "read"
    if path.startswith("/v1/agent/findings/") and path.endswith(_ISSUE_FILER_SUFFIX):
        return "write"
    if (
        path in _ADMIN_POST_EXACT
        or path.startswith(_ADMIN_POST_PREFIX)
        or (method == "POST" and _ADMIN_POST_PATTERN.match(path))
    ):
        return "admin"
    if (
        path.startswith(_READ_POST_PREFIX)
        or path in _READ_POST_EXACT
        or (method == "PUT" and _READ_PUT_PATTERN.match(path))
    ):
        return "read"
    return "write"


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
        # Strategy Lab (spec 0017): the knowledge catalog, the codegen handoff and the trial queue
        (frozenset({"PUT", "GET"}), re.compile(r"/v1/lab/knowledge")),
        (frozenset({"GET"}), re.compile(r"/v1/lab/specs")),
        (frozenset({"POST"}), re.compile(rf"/v1/lab/specs/{_SEG}/(issue|build)")),
        (frozenset({"POST"}), re.compile(r"/v1/lab/trials/claim")),
        (frozenset({"POST"}), re.compile(rf"/v1/lab/trials/{_SEG}/results")),
    ),
    "experiment-promoter": (
        (frozenset({"GET"}), re.compile(rf"/v1/experiments/(promotions|reversals|{_SEG})")),
        # the proof card (JSON / ?format=markdown) is the PR body's evidence section
        (frozenset({"GET"}), re.compile(rf"/v1/experiments/{_SEG}/proof")),
        # lever registry: the nightly lever guard proposes (never merges) a switch-off PR
        # for an active alt-agi lever whose value verdict is HURTS
        (frozenset({"GET"}), re.compile(r"/v1/analytics/levers")),
        (
            frozenset({"POST"}),
            re.compile(rf"/v1/experiments/{_SEG}/(promotion-pr|promotion-status|reversal-pr|reversal-status)"),
        ),
    ),
    "issue-filer": (
        (frozenset({"GET"}), re.compile(r"/v1/agent/findings/escalations")),
        # issue filer (alt_agi/ops/issue_filer.py) state sync: list escalated findings, read one
        (frozenset({"GET"}), re.compile(rf"/v1/agent/findings(/{_SEG})?")),
        (frozenset({"POST"}), re.compile(rf"/v1/agent/findings/{_SEG}/(issue-filed|issue-state)")),
    ),
    # Alertmanager webhook receiver + Prometheus scrape (MONITORING_PRINCIPALS).
    "monitoring": (
        (frozenset({"POST"}), re.compile(r"/v1/ops/alerts/webhook")),
        (frozenset({"GET"}), re.compile(r"/metrics")),
    ),
    # alt-infra's Mattermost bridge (RUN_READER_PRINCIPALS): the run ledger and the records a run
    # produced — job summaries for #trading, chat-action approval outcomes for #decisions.
    "run-reader": (
        (frozenset({"GET"}), re.compile(rf"/v1/agent/runs(/{_SEG})?")),
        # one record by id — never the collection routes under the same prefix (bulk export etc.), and
        # never a pot's ProfileCheck (`profile-check-…`: book weights and rule content; spec 0008 lists
        # the check ids, the bridge must not read the checks)
        (
            frozenset({"GET"}),
            re.compile(r"/v1/intelligence/(?!(history|export|generating|skill-coverage)$)(?!profile-check-)[^/]+"),
        ),
        # pots -> channels reconciliation: list the pots (strategy_id, label, channel_id; spec 0008) and
        # record the channel the bridge created for an advisory pot (spec 0004)
        (frozenset({"GET"}), re.compile(r"/v1/profiles/reviews")),
        (frozenset({"PUT"}), re.compile(rf"/v1/profiles/{_SEG}/channel")),
        # the office brief / wrap and decision cards (spec 0003; alt-infra I2 renders them)
        (frozenset({"GET"}), re.compile(r"/v1/briefing")),
    ),
    # alt-infra's HolmesGPT (@sre, spec 0003): ops facts only — the session dashboard, record
    # freshness, ops alerts, pipeline and agent-tier status, and the sre briefing (kill switch,
    # positions at risk; api/briefing.py refuses any other role for it). Nothing else, no writes.
    "holmesgpt": (
        (frozenset({"GET"}), re.compile(r"/v1/session/today")),
        (frozenset({"GET"}), re.compile(r"/v1/ops/(freshness|alerts)")),
        (frozenset({"GET"}), re.compile(r"/v1/pipeline/status")),
        (frozenset({"GET"}), re.compile(r"/v1/agent/status")),
        (frozenset({"GET"}), re.compile(r"/v1/briefing")),
    ),
}

# @chief (CHIEF_PRINCIPALS, spec 0003) reads everything and writes nothing: GET / HEAD / OPTIONS and
# the pure analytics computations (no persistence) — never skip-replays (it stores snapshots).
_CHIEF_POST = re.compile(r"/v1/analytics/(market|ranking|portfolio|execution|performance)")


def read_only_allows(method: str, path: str) -> bool:
    """What a read-only principal (@chief) may call."""
    method = method.upper()
    if method in ("GET", "HEAD", "OPTIONS"):
        return required_scope(method, path) == "read"
    return method == "POST" and bool(_CHIEF_POST.fullmatch(path.rstrip("/") or "/"))


_OFFICE_WRITE_PATH = "/v1/intelligence"


def office_write_allowed(request: Request, principal: Principal) -> bool:
    """True for exactly ``POST /v1/intelligence`` by a chief principal holding the active office
    run it began (spec 0009). Provenance then requires producer_run_id = that run."""
    if not principal.authenticated or not role_registry().has(principal.name, Role.CHIEF):
        return False
    if request.method.upper() != "POST" or (request.url.path.rstrip("/") or "/") != _OFFICE_WRITE_PATH:
        return False
    from alt_agi.services.agent_runs import office_run_of  # noqa: PLC0415

    return office_run_of(principal.name) is not None


READ_ONLY_CLASSES = (Role.CHIEF, Role.CHAT_READER)


def enforce_read_only(request: Request, principal: Principal) -> None:
    """403 READ_ONLY_PRINCIPAL when @chief or a chat reader (spec 0011) attempts anything but a read
    (or chief's own office write — never a chat reader's), whatever its scopes."""
    if not principal.authenticated:
        return
    registry = role_registry()
    if not any(registry.has(principal.name, role) for role in READ_ONLY_CLASSES):
        return
    if not read_only_allows(request.method, request.url.path) and not office_write_allowed(request, principal):
        raise Forbidden(
            detail={
                "error": "READ_ONLY_PRINCIPAL",
                "principal": principal.name,
                "detail": "this principal reads alt-agi and never writes",
            },
        )


def role_allows(roles: frozenset[str], method: str, path: str) -> bool:
    method = method.upper()
    if method in ("HEAD", "OPTIONS"):
        method = "GET"
    path = path.rstrip("/") or "/"
    return any(
        method in methods and pattern.fullmatch(path)
        for role in roles
        for methods, pattern in ROLE_ALLOWLISTS.get(role, ())
    )


def enforce_role_confinement(request: Request, principal: Principal) -> None:
    """403 ROLE_PRINCIPAL_FORBIDDEN when a role principal leaves its allow-list."""
    roles = principal_roles(principal.name) if principal.authenticated else frozenset()
    if roles and not role_allows(roles, request.method, request.url.path):
        raise Forbidden(
            detail={
                "error": "ROLE_PRINCIPAL_FORBIDDEN",
                "principal": principal.name,
                "roles": sorted(roles),
                "detail": "this principal may only call its role's endpoints",
            },
        )


_ANONYMOUS_TEST = ANONYMOUS_TEST_PRINCIPAL
_BEARER_CHALLENGE = BEARER_CHALLENGE


def resolve_principal(request: Request) -> Principal:
    """Authenticate the request (cached on request.state). Raises 401/503."""
    cached = getattr(request.state, "principal", None)
    if isinstance(cached, Principal):
        return cached
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") and len(auth) > 7 else None
    principal = resolve_bearer_token(token)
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
        raise Forbidden({"error": "INSUFFICIENT_SCOPE", "required_scope": scope, "principal": principal.name})


def _enforce_environment_query(request: Request, principal: Principal) -> None:
    if principal.environments is None:
        return
    env = request.query_params.get("environment")
    enforce_environment(principal, env)
    if not env and request.query_params.get("exclude_fixtures", "").lower() == "false":
        raise environment_forbidden(
            principal, "exclude_fixtures=false requires an explicit environment for this principal"
        )


async def require_token(request: Request) -> Principal:
    """Authenticate and enforce the scope required by the central policy."""
    scope = required_scope(request.method, request.url.path)
    if scope == "admin":
        request.state.admin_audit = {"params": await _audit_params(request), "actor": "unknown", "authenticated": False}
    principal = resolve_principal(request)
    if scope == "admin":
        request.state.admin_audit.update(actor=principal.name, authenticated=principal.authenticated)
    enforce_role_confinement(request, principal)
    enforce_read_only(request, principal)
    if not office_write_allowed(request, principal):  # chief's read token, inside its own office run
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
