"""Principals and the domain authorisation rules that do not depend on HTTP.

Token parsing / constant-time authentication, the ``Principal`` value object, role
membership (the *_PRINCIPALS settings) and the environment-access rule. Raised errors are
domain errors (``alt_agi.contracts.errors``); ``alt_agi.api.errors`` maps them to HTTP with
exactly the bodies the routers used to build. ``alt_agi.api.auth`` re-exports every name
(back-compat) and keeps the HTTP-only parts (scope policy by path, role allow-lists,
request resolution).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from alt_agi.config import KNOWN_DEFAULT_TOKENS, settings
from alt_agi.contracts.core import SourceType
from alt_agi.contracts.errors import EnvironmentForbidden, Forbidden, ServiceUnavailable, Unauthorized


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
        if self.environments is None or source_type == SourceType.PUBLIC_OBSERVATION.value:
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


def _token_list(raw_tokens: str) -> list[Any]:
    try:
        data = json.loads(raw_tokens)
    except json.JSONDecodeError as exc:
        raise TokenConfigError(f"ALT_AGI_API_TOKENS is not valid JSON: {exc.msg}") from None
    if not isinstance(data, list):
        raise TokenConfigError("ALT_AGI_API_TOKENS must be a JSON list")
    return data


def _token_name(i: int, item: Any, names: set[str]) -> str:
    if not isinstance(item, dict):
        raise TokenConfigError(f"ALT_AGI_API_TOKENS[{i}] must be an object")
    name = str(item.get("name") or "").strip()
    if not name:
        raise TokenConfigError(f"ALT_AGI_API_TOKENS[{i}] is missing 'name'")
    if name in names or name == LEGACY_PRINCIPAL:
        raise TokenConfigError(f"ALT_AGI_API_TOKENS: duplicate/reserved name '{name}'")
    return name


def _token_scopes(name: str, item: dict[str, Any]) -> frozenset[str]:
    scopes = item.get("scopes")
    if not isinstance(scopes, list) or not scopes or any(s not in _RANK for s in scopes):
        raise TokenConfigError(f"ALT_AGI_API_TOKENS['{name}'].scopes must be a non-empty subset of {list(SCOPES)}")
    return frozenset(scopes)


def _token_digest(name: str, item: dict[str, Any]) -> bytes:
    has_plain, has_hash = "token" in item, "token_sha256" in item
    if has_plain == has_hash:
        raise TokenConfigError(f"ALT_AGI_API_TOKENS['{name}'] needs exactly one of 'token' or 'token_sha256'")
    if has_plain:
        tok = str(item["token"])
        if len(tok) < 16:
            raise TokenConfigError(f"ALT_AGI_API_TOKENS['{name}'].token must be >= 16 chars")
        return _sha256(tok)
    try:
        digest = bytes.fromhex(str(item["token_sha256"]).strip().lower())
    except ValueError:
        raise TokenConfigError(f"ALT_AGI_API_TOKENS['{name}'].token_sha256 is not hex") from None
    if len(digest) != 32:
        raise TokenConfigError(f"ALT_AGI_API_TOKENS['{name}'].token_sha256 must be 64 hex chars")
    return digest


def _token_environments(name: str, item: dict[str, Any]) -> frozenset[str] | None:
    envs = item.get("environments")
    if envs is None:
        return None
    if not isinstance(envs, list) or not envs or any(not isinstance(e, str) or not e.strip() for e in envs):
        raise TokenConfigError(
            f"ALT_AGI_API_TOKENS['{name}'].environments must be a non-empty list of "
            'environment names (e.g. ["paper"])'
        )
    return frozenset(e.strip() for e in envs)


@lru_cache(maxsize=8)
def _parse_tokens(raw_tokens: str, legacy: str) -> tuple[_TokenEntry, ...]:
    entries: list[_TokenEntry] = []
    names: set[str] = set()
    for i, item in enumerate(_token_list(raw_tokens) if raw_tokens.strip() else []):
        name = _token_name(i, item, names)
        names.add(name)
        scopes = _token_scopes(name, item)
        digest = _token_digest(name, item)
        entries.append(_TokenEntry(name, digest, scopes, _token_environments(name, item)))
    if legacy:
        entries.append(_TokenEntry(LEGACY_PRINCIPAL, _sha256(legacy), frozenset({"admin"})))
    return tuple(entries)


def configured_tokens() -> tuple[_TokenEntry, ...]:
    return _parse_tokens(settings.API_TOKENS.get_secret_value(), settings.API_TOKEN.get_secret_value())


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


def _names(raw: str | None) -> frozenset[str]:
    return frozenset(p.strip() for p in (raw or "").split(",") if p.strip())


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
    return (
        _names(settings.EXPERIMENT_RUNNER_PRINCIPALS)
        | _names(settings.EXPERIMENT_PROMOTER_PRINCIPALS)
        | _names(settings.ISSUE_FILER_PRINCIPALS)
        | _names(settings.MONITORING_PRINCIPALS)
    )


ANONYMOUS_TEST_PRINCIPAL = Principal("anonymous-test", frozenset({"admin"}), authenticated=False)
BEARER_CHALLENGE = {"WWW-Authenticate": "Bearer"}


def resolve_bearer_token(token: str | None) -> Principal:
    """The principal a request presenting ``Authorization: Bearer <token>`` acts as.

    The one authentication rule shared by HTTP (``alt_agi.api.auth.resolve_principal``)
    and in-process callers (the pipeline's in-process transport): auth skipped in
    test/fixture → the anonymous test principal; no tokens configured → 503; a missing or
    unknown token → 401 with the Bearer challenge."""
    if not settings.require_auth:
        return ANONYMOUS_TEST_PRINCIPAL
    if not configured_tokens():
        raise ServiceUnavailable(detail="API tokens not configured")
    principal = authenticate(token) if token else None
    if principal is None:
        raise Unauthorized(detail="Unauthorized", headers=BEARER_CHALLENGE)
    return principal


def require_named_principal(principal: Principal, names: frozenset[str], setting: str) -> None:
    """403 PRINCIPAL_NOT_ALLOWED unless ``principal`` is one of ``names`` (endpoint-level
    check on top of the scope policy). Auth-skipped test/fixture requests pass."""
    if not principal.authenticated:
        return
    if principal.name not in names:
        raise Forbidden(
            detail={
                "error": "PRINCIPAL_NOT_ALLOWED",
                "principal": principal.name,
                "detail": f"only principals listed in ALT_AGI_{setting} may call this endpoint",
            },
        )


def environment_forbidden(principal: Principal, what: str) -> EnvironmentForbidden:
    return EnvironmentForbidden(
        detail={
            "error": "ENVIRONMENT_FORBIDDEN",
            "principal": principal.name,
            "allowed_environments": sorted(principal.environments or ()),
            "detail": what,
        },
    )


def enforce_environment(principal: Any, environment: str | None) -> None:
    """403 when ``principal`` may not access ``environment`` (requested scope)."""
    if isinstance(principal, Principal) and not principal.can_access_environment(environment):
        raise environment_forbidden(principal, f"environment {environment!r} is not allowed for this principal")


def enforce_record_access(principal: Any, source_type: str | None, environment: str | None) -> None:
    """403 when ``principal`` may not read/write a record of this source_type/environment."""
    if isinstance(principal, Principal) and not principal.can_access_record(source_type, environment):
        raise environment_forbidden(
            principal, f"{source_type} record in environment {environment!r} is not allowed for this principal"
        )
