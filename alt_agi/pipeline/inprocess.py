"""In-process pipeline transport: the REST calls the pipeline makes, answered by calling
the services directly as the pipeline principal — no network hop, same rules.

Every route reproduces what the HTTP stack does around the use case, in the same order:

1. request body size cap (``MAX_REQUEST_BODY_BYTES`` / ``MAX_LARGE_REQUEST_BODY_BYTES``) → 413;
2. bearer-token resolution (``services.principals.resolve_bearer_token``) → 401 / 503;
3. ``/v1/market-data/*``: the per-principal ``market-data`` rate limit → 429;
4. role confinement, the central scope policy and the ``environment=`` query check → 403;
5. query / body validation with the router's own constraints → 422;
6. the use case; ``DomainError`` → ``{"detail": ...}`` with its status code and headers.

Request bodies are JSON round-tripped exactly as httpx encodes them; responses are
serialised exactly as FastAPI serialises a ``-> dict`` route (pydantic ``dump_json``) and
parsed back, so callers get byte-identical JSON. A non-2xx outcome raises
``httpx.HTTPStatusError`` from a synthesised ``httpx.Response``, like ``raise_for_status``.

Threading: pipeline skills are synchronous and run on the pipeline's worker threads; the
services are async and use the single-writer DuckDB executor. Sync calls are marshalled
onto the application's event loop with ``asyncio.run_coroutine_threadsafe`` and the
worker thread waits (bounded by the request timeout). This is the same execution context
an HTTP request handler has (events are published on the loop thread), the loop is never
blocked, and no nested loop is created. Calling the sync API from the loop thread itself
would deadlock and raises instead; async callers on the loop use ``arequest``.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import re
from http import HTTPStatus
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from alt_agi.config import settings
from alt_agi.contracts.errors import DomainError, Forbidden
from alt_agi.services import analytics as analytics_svc
from alt_agi.services import extractor_runs as extractor_runs_svc
from alt_agi.services import intelligence as intel_svc
from alt_agi.services import market_data as md_svc
from alt_agi.services import ratelimit as ratelimit_svc
from alt_agi.services import snapshots as snap_svc
from alt_agi.services.principals import (
    Principal,
    enforce_environment,
    environment_forbidden,
    principal_roles,
    resolve_bearer_token,
)

logger = logging.getLogger(__name__)
# Failed publishes are logged under the skills' logger, exactly like the HTTP transport.
logger_det = logging.getLogger("alt_agi.pipeline.deterministic")

INPROCESS_BASE_URL = "http://alt-agi.inprocess"
_DICT_RESPONSE = TypeAdapter(dict)
_DICT_BODY = TypeAdapter(dict[str, Any])  # a ``body: dict[str, Any]`` route parameter


# ── query models: the routers' Query(...) constraints (drift-tested against OpenAPI) ──


class _Query(BaseModel):
    # FastAPI ignores unknown query parameters; so do we.
    model_config = ConfigDict(extra="ignore")


class IntelligenceListParams(_Query):
    skill_name: str | None = None
    strategy_id: str | None = None
    environment: str | None = None
    account_ref: str | None = None
    session_date: str | None = None
    source_type: str | None = None
    typed_output_type: str | None = None
    as_of_before: str | None = None
    updated_since: str | None = None
    exclude_expired: bool = True
    exclude_fixtures: bool = True
    exclude_superseded: bool = True
    known_at: str | None = None
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0)


class SnapshotListParams(_Query):
    snapshot_type: str | None = None
    source_type: str | None = None
    strategy_id: str | None = None
    session_date: str | None = None
    environment: str | None = None
    exclude_fixtures: bool = True
    known_at: str | None = None
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0)
    trusted_candidate_producers: bool = False


class DailyBarsParams(_Query):
    symbols: str = "SPY,QQQ,IWM,VIX"
    days: int = Field(10, ge=5, le=252)
    before: date | None = None


class RegimeInputsParams(_Query):
    days: int = Field(10, ge=5, le=252)
    before: date | None = None


class SecFilingsParams(_Query):
    symbol: str
    forms: str = "8-K,10-Q,10-K"
    max_results: int = Field(10, ge=1, le=50)


class IntradayParams(_Query):
    symbol: str
    interval: str = "5m"
    days: int = Field(1, ge=1, le=5)


# ── handlers ─────────────────────────────────────────────────────────────────


async def _list_intelligence(p: IntelligenceListParams, principal: Principal) -> dict[str, Any]:
    return await intel_svc.list_intelligence(intel_svc.IntelligenceQuery(**p.model_dump()), principal)


async def _list_snapshots(p: SnapshotListParams, _principal: Principal) -> dict[str, Any]:
    q = snap_svc.SnapshotQuery(**{**p.model_dump(), "known_at": intel_svc.parse_known_at(p.known_at)})
    return await snap_svc.list_snapshots(q)


async def _daily(p: DailyBarsParams, _principal: Principal) -> dict[str, Any]:
    return await md_svc.daily_bars(p.symbols, p.days, p.before)


async def _regime_inputs(p: RegimeInputsParams, _principal: Principal) -> dict[str, Any]:
    return await md_svc.regime_inputs(p.days, p.before)


async def _sec_filings(p: SecFilingsParams, _principal: Principal) -> dict[str, Any]:
    return await md_svc.sec_filings(p.symbol, p.forms, p.max_results)


async def _intraday(p: IntradayParams, _principal: Principal) -> dict[str, Any]:
    return await md_svc.intraday_bars(p.symbol, p.interval, p.days)


async def _publish_intelligence(body: dict[str, Any], principal: Principal) -> dict[str, Any]:
    # The deterministic pipeline publishes operational records only, never an agent's
    # AdvisoryAnalysis, so the router's advisory-findings hook (agent tier) does not apply.
    cmd = intel_svc.PublishIntelligence(body=body, principal=principal)
    return (await intel_svc.publish_intelligence(cmd)).as_response()


async def _market_analytics(body: dict[str, Any], _principal: Principal) -> dict[str, Any]:
    return analytics_svc.market_features(body)


async def _ranking_analytics(body: dict[str, Any], _principal: Principal) -> dict[str, Any]:
    return analytics_svc.rank(body)


async def _record_extractor_run(body: extractor_runs_svc.ExtractorRunIn, principal: Principal) -> dict[str, Any]:
    return await extractor_runs_svc.record_run(body, principal)


@dataclass(frozen=True)
class Route:
    method: str
    template: str  # route template, also the metrics label
    scope: str  # the central scope policy's verdict for this route (api.auth.required_scope)
    handler: Callable[..., Awaitable[dict[str, Any]]]
    params: type[_Query] | None = None
    status_code: int = 200
    body_model: type[BaseModel] | None = None  # typed request body (else ``dict[str, Any]``)
    rate_bucket: str | None = None
    large_body: bool = False


ROUTES: dict[tuple[str, str], Route] = {
    (r.method, r.template): r
    for r in (
        Route("GET", "/v1/intelligence", "read", _list_intelligence, IntelligenceListParams),
        Route("GET", "/v1/snapshots", "read", _list_snapshots, SnapshotListParams),
        Route("GET", "/v1/market-data/daily", "read", _daily, DailyBarsParams, rate_bucket="market-data"),
        Route(
            "GET",
            "/v1/market-data/regime-inputs",
            "read",
            _regime_inputs,
            RegimeInputsParams,
            rate_bucket="market-data",
        ),
        Route("GET", "/v1/market-data/sec-filings", "read", _sec_filings, SecFilingsParams, rate_bucket="market-data"),
        Route("GET", "/v1/market-data/intraday", "read", _intraday, IntradayParams, rate_bucket="market-data"),
        Route("POST", "/v1/intelligence", "write", _publish_intelligence, status_code=201, large_body=True),
        Route("POST", "/v1/analytics/market", "read", _market_analytics),
        Route("POST", "/v1/analytics/ranking", "read", _ranking_analytics),
        Route(
            "POST",
            "/v1/extractors/runs",
            "write",
            _record_extractor_run,
            body_model=extractor_runs_svc.ExtractorRunIn,
            status_code=201,
        ),
    )
}
# GET /v1/intelligence/{intelligence_id}: the reserved sub-paths are other routes over HTTP.
_INTELLIGENCE_BY_ID = re.compile(r"^/v1/intelligence/(?P<id>[^/]+)$")
_INTELLIGENCE_SUBPATHS = frozenset({"history", "skill-coverage", "generating", "export"})
INTELLIGENCE_BY_ID_TEMPLATE = "/v1/intelligence/{intelligence_id}"


class UnsupportedRoute(LookupError):
    """The pipeline called a path the in-process transport does not serve (a bug)."""

    def __init__(self, method: str, path: str) -> None:
        super().__init__(f"in-process transport does not serve {method} {path}")


class NoEventLoop(RuntimeError):
    def __init__(self) -> None:
        super().__init__("in-process pipeline transport needs the application event loop (none was captured)")


class CalledOnEventLoop(RuntimeError):
    def __init__(self) -> None:
        super().__init__("in-process pipeline transport called synchronously on the event loop thread (deadlock)")


class InProcessTimeout(httpx.ReadTimeout):
    def __init__(self, method: str, path: str, timeout: float) -> None:
        super().__init__(f"in-process {method} {path} timed out after {timeout}s")


# ── wire-format helpers ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class Reply:
    """An HTTP-equivalent outcome: status, parsed JSON body (or text), headers."""

    status_code: int
    body: Any
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def is_success(self) -> bool:
        return HTTPStatus.OK <= self.status_code < HTTPStatus.MULTIPLE_CHOICES


def _query_value(v: Any) -> str:
    """httpx's query-parameter encoding of a primitive value."""
    if v is True:
        return "true"
    if v is False:
        return "false"
    if v is None:
        return ""
    return str(v)


def _wire_body(body: Any) -> tuple[Any, int]:
    """(body as the server would parse it, encoded size) — httpx's JSON encoding."""
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return json.loads(raw), len(raw)


def _json_reply(status_code: int, value: Any) -> Reply:
    """FastAPI's serialisation of a ``-> dict`` route result."""
    return Reply(status_code, json.loads(_DICT_RESPONSE.dump_json(value, by_alias=True)))


def _error_reply(exc: DomainError) -> Reply:
    body = json.loads(json.dumps({"detail": exc.detail}, ensure_ascii=False, allow_nan=False))
    return Reply(exc.status_code, body, dict(exc.headers or {}))


def _validation_reply(exc: ValidationError, where: str) -> Reply:
    errors = [{**e, "loc": [where, *e["loc"]]} for e in exc.errors(include_url=False)]
    return Reply(422, {"detail": jsonable_encoder(errors)})


def _body_limit(route: Route) -> int:
    if route.large_body:
        return max(settings.MAX_LARGE_REQUEST_BODY_BYTES, settings.MAX_REQUEST_BODY_BYTES)
    return settings.MAX_REQUEST_BODY_BYTES


def _enforce_policy(principal: Principal, route: Route, query: dict[str, str]) -> None:
    """``api.auth.require_token`` for this route: role confinement, scope, environment query."""
    roles = principal_roles(principal.name) if principal.authenticated else frozenset()
    if roles:  # no role allow-list contains a pipeline route
        raise Forbidden(
            detail={
                "error": "ROLE_PRINCIPAL_FORBIDDEN",
                "principal": principal.name,
                "roles": sorted(roles),
                "detail": "this principal may only call its role's endpoints",
            },
        )
    if not principal.has(route.scope):
        raise Forbidden({"error": "INSUFFICIENT_SCOPE", "required_scope": route.scope, "principal": principal.name})
    if principal.environments is None:
        return
    env = query.get("environment")
    enforce_environment(principal, env)
    if not env and query.get("exclude_fixtures", "").lower() == "false":
        raise environment_forbidden(
            principal, "exclude_fixtures=false requires an explicit environment for this principal"
        )


def _resolve(method: str, path: str) -> tuple[Route, dict[str, str]]:
    route = ROUTES.get((method, path))
    if route is not None:
        return route, {}
    m = _INTELLIGENCE_BY_ID.match(path)
    if method == "GET" and m and m["id"] not in _INTELLIGENCE_SUBPATHS:
        return _BY_ID_ROUTE, {"intelligence_id": m["id"]}
    raise UnsupportedRoute(method, path)


async def _get_intelligence(path_params: dict[str, str], principal: Principal) -> dict[str, Any]:
    return await intel_svc.get_intelligence(path_params["intelligence_id"], principal)


_BY_ID_ROUTE = Route("GET", INTELLIGENCE_BY_ID_TEMPLATE, "read", _get_intelligence)


def route_template(method: str, path: str) -> str:
    try:
        return _resolve(method, path)[0].template
    except UnsupportedRoute:
        return "unsupported"


# ── the transport ────────────────────────────────────────────────────────────


class InProcessTransport:
    """Pipeline REST calls served in-process as the principal ``token`` authenticates to."""

    def __init__(self, token: str, *, loop: asyncio.AbstractEventLoop | None = None, timeout: float = 30.0) -> None:
        self._token = token
        self._loop = loop
        self._timeout = timeout

    # async core (runs on the application loop) ----------------------------------------

    async def arequest(self, method: str, path: str, params: dict[str, Any] | None = None, body: Any = None) -> Reply:
        """The HTTP-equivalent outcome of ``method path`` (never raises for an HTTP error)."""
        route, path_params = _resolve(method, path)
        query = {k: _query_value(v) for k, v in (params or {}).items()}
        try:
            return await self._dispatch(route, path_params, query, body)
        except DomainError as exc:
            return _error_reply(exc)
        except Exception:  # what the server's error middleware turns into a bare 500
            logger.exception("pipeline: in-process %s %s failed", method, path)
            return Reply(500, "Internal Server Error")

    async def _dispatch(self, route: Route, path_params: dict[str, str], query: dict[str, str], body: Any) -> Reply:
        payload = None
        if route.method == "POST":
            payload, size = _wire_body(body)
            if size > _body_limit(route):
                return Reply(413, {"detail": {"error": "REQUEST_TOO_LARGE", "max_bytes": _body_limit(route)}})
        principal = resolve_bearer_token(self._token)
        if route.rate_bucket:
            key = principal.name if principal.authenticated else "inprocess"
            ratelimit_svc.enforce(route.rate_bucket, settings.RATE_LIMIT_MARKET_DATA, key)
        _enforce_policy(principal, route, query)
        if route.params is not None:
            try:
                parsed = route.params.model_validate(query)
            except ValidationError as exc:
                return _validation_reply(exc, "query")
            return _json_reply(route.status_code, await route.handler(parsed, principal))
        if route is _BY_ID_ROUTE:
            return _json_reply(route.status_code, await route.handler(path_params, principal))
        try:
            arg = route.body_model.model_validate(payload) if route.body_model else _DICT_BODY.validate_python(payload)
        except ValidationError as exc:
            return _validation_reply(exc, "body")
        return _json_reply(route.status_code, await route.handler(arg, principal))

    async def apreflight_publish(self, body: dict[str, Any]) -> Reply:
        """What ``POST /v1/intelligence`` would answer now, without writing (shadow mode)."""
        try:
            payload, size = _wire_body(body)
            route = ROUTES[("POST", "/v1/intelligence")]
            if size > _body_limit(route):
                return Reply(413, {"detail": {"error": "REQUEST_TOO_LARGE", "max_bytes": _body_limit(route)}})
            principal = resolve_bearer_token(self._token)
            _enforce_policy(principal, route, {})
            cmd = intel_svc.PublishIntelligence(body=payload, principal=principal)
            outcome = await intel_svc.preflight_intelligence(cmd)
            return Reply(201, {"created": outcome.created, "intelligence_id": outcome.intelligence_id})
        except DomainError as exc:
            return _error_reply(exc)
        except Exception:
            logger.exception("pipeline: in-process preflight of %s failed", body.get("intelligence_id"))
            return Reply(500, "Internal Server Error")

    # sync API (pipeline worker threads) -------------------------------------------------

    def _call(self, make: Callable[[], Coroutine[Any, Any, Reply]], method: str, path: str) -> Reply:
        loop = self._loop
        if loop is None:
            raise NoEventLoop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            raise CalledOnEventLoop
        fut = _schedule(make, loop)
        try:
            return fut.result(timeout=self._timeout)
        except concurrent.futures.TimeoutError:
            fut.cancel()
            raise InProcessTimeout(method, path, self._timeout) from None

    def request(self, method: str, path: str, params: dict[str, Any] | None = None, body: Any = None) -> Reply:
        return self._call(lambda: self.arequest(method, path, params, body), method, path)

    def preflight_publish(self, body: dict[str, Any]) -> Reply:
        return self._call(lambda: self.apreflight_publish(body), "POST", "/v1/intelligence")

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return raise_for_status("GET", path, params, self.request("GET", path, params))

    def post(self, path: str, body: dict[str, Any]) -> Any:
        reply = self.request("POST", path, body=body)
        if not reply.is_success:
            logger_det.error("pipeline: POST %s failed %d: %s", path, reply.status_code, _text(reply)[:500])
        return raise_for_status("POST", path, None, reply)


def _schedule(
    make: Callable[[], Coroutine[Any, Any, Reply]], loop: asyncio.AbstractEventLoop
) -> concurrent.futures.Future[Reply]:
    """Run ``make()`` on ``loop`` from another thread.

    Unlike ``run_coroutine_threadsafe(make(), loop)``, the coroutine is created on the loop
    thread, only once it is actually about to run: a call that times out before the loop
    picks it up (busy / stopped loop), is cancelled first, or targets a closed loop (raises
    ``RuntimeError`` here) never leaves an un-awaited coroutine behind."""
    fut: concurrent.futures.Future[Reply] = concurrent.futures.Future()

    def _start() -> None:
        if not fut.set_running_or_notify_cancel():
            return  # cancelled (timed out) before it started: never created
        task = loop.create_task(make())

        def _done(t: asyncio.Task[Reply]) -> None:
            # Once started the request runs to completion, like an HTTP request whose
            # client stopped waiting; its outcome is delivered only if still awaited.
            if t.cancelled():
                fut.set_exception(concurrent.futures.CancelledError())
            elif (exc := t.exception()) is not None:
                fut.set_exception(exc)
            else:
                fut.set_result(t.result())

        task.add_done_callback(_done)

    loop.call_soon_threadsafe(_start)
    return fut


def _text(reply: Reply) -> str:
    return (
        reply.body if isinstance(reply.body, str) else json.dumps(reply.body, ensure_ascii=False, separators=(",", ":"))
    )


def to_response(method: str, path: str, params: dict[str, Any] | None, reply: Reply) -> httpx.Response:
    """The ``httpx.Response`` an HTTP call with this outcome would have produced."""
    query = f"?{urlencode({k: _query_value(v) for k, v in params.items()})}" if params else ""
    request = httpx.Request(method, f"{INPROCESS_BASE_URL}{path}{query}")
    if isinstance(reply.body, str):
        return httpx.Response(reply.status_code, text=reply.body, headers=reply.headers, request=request)
    return httpx.Response(reply.status_code, json=reply.body, headers=reply.headers, request=request)


def raise_for_status(method: str, path: str, params: dict[str, Any] | None, reply: Reply) -> Any:
    """``reply.body`` on 2xx; otherwise ``httpx.HTTPStatusError`` exactly like ``raise_for_status``."""
    if reply.is_success:
        return reply.body
    to_response(method, path, params, reply).raise_for_status()
    raise AssertionError("unreachable")  # pragma: no cover
