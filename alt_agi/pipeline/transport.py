"""How the deterministic pipeline reaches alt-agi's own use cases.

The skills (``alt_agi.pipeline.deterministic``) call ``runner._get(path, params)`` /
``runner._post(path, body)`` with REST paths and get JSON back; a non-2xx outcome raises
``httpx.HTTPStatusError`` whatever the transport, so skill code (409 re-publish, 403 on a
non-deterministic writer, ...) is transport-agnostic.

``ALT_AGI_PIPELINE_TRANSPORT`` selects the transport (refactoring plan step 16):

* ``http`` (default): ``HttpTransport`` — REST over ``API_URL`` with the pipeline token,
  the historical behaviour.
* ``inprocess``: ``alt_agi.pipeline.inprocess.InProcessTransport`` — the same services
  called directly as the principal the token authenticates to (same validation,
  provenance, isolation, supersession and digest rules; no network hop).
* ``both``: ``ShadowTransport`` — HTTP stays authoritative; the in-process path is run
  alongside and any difference is logged and counted (never published twice).

Switching the production default to ``inprocess`` is a separate decision, taken after a
few sessions of ``both`` with ``altagi_pipeline_transport_mismatches_total`` at 0.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from http import HTTPStatus
from typing import Any, Protocol

import httpx

from alt_agi import observability
from alt_agi.config import settings
from alt_agi.extractors.recorder import HttpRunRecorder, RunRecorder, TransportRunRecorder
from alt_agi.pipeline.inprocess import InProcessTransport, Reply, route_template

logger = logging.getLogger("alt_agi.pipeline.deterministic")

TRANSPORT_MODES = ("http", "inprocess", "both")
HTTP_OK = HTTPStatus.OK


class UnknownTransportMode(ValueError):
    def __init__(self, mode: object) -> None:
        super().__init__(f"ALT_AGI_PIPELINE_TRANSPORT must be one of {TRANSPORT_MODES}, got {mode!r}")


class Transport(Protocol):
    """Synchronous REST-shaped calls from pipeline worker threads."""

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any: ...

    def post(self, path: str, body: dict[str, Any]) -> Any: ...


def log_failed_post(path: str, resp: httpx.Response) -> None:
    logger.error("pipeline: POST %s failed %d: %s", path, resp.status_code, resp.text[:500])


class HttpTransport:
    """REST over ``base_url`` with a bearer token. Uses the module-level ``httpx.get`` /
    ``httpx.post`` (tests patching those keep working) unless an ``httpx.Client`` is given
    (whose own timeout configuration then applies)."""

    def __init__(self, base_url: str, token: str, timeout: float = 30.0, client: httpx.Client | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        self._timeout = timeout
        self._client = client

    def _timeout_kw(self) -> dict[str, Any]:
        # An injected client carries its own timeout configuration.
        return {} if self._client is not None else {"timeout": self._timeout}

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        send = self._client.get if self._client is not None else httpx.get
        resp = send(f"{self._base}{path}", headers=self._headers, params=params, **self._timeout_kw())
        resp.raise_for_status()
        return resp.json()

    def post(self, path: str, body: dict[str, Any]) -> Any:
        send = self._client.post if self._client is not None else httpx.post
        resp = send(f"{self._base}{path}", headers=self._headers, json=body, **self._timeout_kw())
        if not resp.is_success:
            log_failed_post(path, resp)
        resp.raise_for_status()
        return resp.json()


def http_reply(resp: httpx.Response) -> Reply:
    try:
        body: Any = resp.json()
    except ValueError:
        body = resp.text
    return Reply(resp.status_code, body)


def _brief(value: Any) -> str:
    return (value if isinstance(value, str) else json.dumps(value, default=str, sort_keys=True))[:300]


class ShadowTransport:
    """``PIPELINE_TRANSPORT=both``: HTTP is authoritative (its result or error is what the
    skill sees); the in-process path runs alongside and differences are logged + counted.

    * GET and the pure ``POST /v1/analytics/*`` calls are mirrored after the HTTP call
      (same database state, provider caches shared) and the outcomes compared.
    * ``POST /v1/intelligence`` is never sent twice: the in-process *preflight*
      (every publish rule, no write) runs first and its predicted outcome (status,
      ``created``/``intelligence_id`` or the error body) is compared with HTTP's.
    * Anything else (``POST /v1/extractors/runs``) goes over HTTP only.
    The shadow side can never fail or slow-fail the pipeline beyond its own timeout."""

    def __init__(self, primary: HttpTransport, shadow: InProcessTransport) -> None:
        self._primary = primary
        self._shadow = shadow

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._mirrored("GET", path, params, None, lambda: self._primary.get(path, params))

    def post(self, path: str, body: dict[str, Any]) -> Any:
        if path == "/v1/intelligence":
            predicted = self._shadow_reply(lambda: self._shadow.preflight_publish(body), "POST", path)
            return self._compared("POST", path, predicted, lambda: self._primary.post(path, body), publish=True)
        if path.startswith("/v1/analytics/"):
            return self._mirrored("POST", path, None, body, lambda: self._primary.post(path, body))
        return self._primary.post(path, body)

    def _mirrored(self, method: str, path: str, params: Any, body: Any, call: Callable[[], Any]) -> Any:
        try:
            result = call()
        except httpx.HTTPStatusError as exc:
            shadow = self._shadow_reply(lambda: self._shadow.request(method, path, params, body), method, path)
            self._compare(method, path, http_reply(exc.response), shadow, publish=False)
            raise
        shadow = self._shadow_reply(lambda: self._shadow.request(method, path, params, body), method, path)
        self._compare(method, path, Reply(200, result), shadow, publish=False)
        return result

    def _compared(
        self, method: str, path: str, predicted: Reply | None, call: Callable[[], Any], *, publish: bool
    ) -> Any:
        try:
            result = call()
        except httpx.HTTPStatusError as exc:
            self._compare(method, path, http_reply(exc.response), predicted, publish=publish)
            raise
        self._compare(method, path, Reply(201, result), predicted, publish=publish)
        return result

    def _shadow_reply(self, call: Callable[[], Reply], method: str, path: str) -> Reply | None:
        try:
            return call()
        except Exception as exc:  # the shadow must never break the authoritative path
            logger.warning(
                "pipeline: in-process shadow %s %s raised %s", method, path, type(exc).__name__, exc_info=True
            )
            return None

    def _compare(self, method: str, path: str, http: Reply, shadow: Reply | None, *, publish: bool) -> None:
        compare_replies(method, path, http, shadow, publish=publish)


def _same(http: Reply, shadow: Reply, publish: bool) -> bool:
    if http.is_success != shadow.is_success:
        return False
    if not http.is_success:
        return http.status_code == shadow.status_code and http.body == shadow.body
    if publish:  # a replay's HTTP answer also carries the stored record
        keys = ("created", "intelligence_id")
        return all(http.body.get(k) == shadow.body.get(k) for k in keys)
    return http.body == shadow.body


def compare_replies(method: str, path: str, http: Reply, shadow: Reply | None, *, publish: bool = False) -> bool:
    """True when the in-process outcome matches HTTP's; otherwise log + count a mismatch."""
    if shadow is not None and _same(http, shadow, publish):
        return True
    route = route_template(method, path)
    observability.inc_metric(observability.PIPELINE_TRANSPORT_MISMATCHES, method=method, route=route)
    logger.warning(
        "pipeline: transport mismatch %s %s — http %s %s | in-process %s %s",
        method,
        path,
        http.status_code,
        _brief(http.body),
        shadow.status_code if shadow else "error",
        _brief(shadow.body) if shadow else "",
    )
    return False


def transport_mode() -> str:
    mode = settings.PIPELINE_TRANSPORT
    if mode not in TRANSPORT_MODES:  # pydantic validates the env var; guard monkeypatched values
        raise UnknownTransportMode(mode)
    return mode


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def build_transport(
    base_url: str,
    token: str,
    timeout: float = 30.0,
    *,
    mode: str | None = None,
    loop: asyncio.AbstractEventLoop | None = None,
) -> Transport:
    """The transport for ``mode`` (default: ``settings.PIPELINE_TRANSPORT``).

    In-process transports run the services on the application's event loop: ``loop``
    defaults to the loop running in the calling thread (runners are built in the
    pipeline's async jobs, then used from its worker threads)."""
    mode = mode or transport_mode()
    if mode == "http":
        return HttpTransport(base_url, token, timeout)
    inproc = InProcessTransport(token, loop=loop or _running_loop(), timeout=timeout)
    if mode == "inprocess":
        return inproc
    return ShadowTransport(HttpTransport(base_url, token, timeout), inproc)


def run_recorder(base_url: str, token: str) -> RunRecorder:
    """Where the pipeline's extractor records its runs (POST /v1/extractors/runs).

    ``inprocess``: through the in-process transport. ``http`` and ``both``: over HTTP
    (the recorder writes, so the shadow mode does not mirror it)."""
    if transport_mode() == "inprocess":
        return TransportRunRecorder(InProcessTransport(token, loop=_running_loop(), timeout=5.0))
    return HttpRunRecorder(base_url, token)


# ── async reads from the pipeline's own jobs (runner.py, on the event loop) ───────


def _bearer(headers: dict[str, str]) -> str:
    auth = headers.get("Authorization", "")
    return auth[7:] if auth.startswith("Bearer ") else ""


async def api_get(
    base: str, headers: dict[str, str], path: str, params: dict[str, Any], timeout: float
) -> tuple[int, Any]:
    """(status, JSON body — None unless 200) of ``GET path`` as the pipeline principal,
    over HTTP or in-process per ``ALT_AGI_PIPELINE_TRANSPORT`` (``both``: HTTP answers,
    the in-process result is compared)."""
    mode = transport_mode()
    if mode == "inprocess":
        reply = await InProcessTransport(_bearer(headers)).arequest("GET", path, params)
        return reply.status_code, (reply.body if reply.status_code == HTTP_OK else None)
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.get(f"{base}{path}", params=params, headers=headers)
    body = r.json() if r.status_code == HTTP_OK else None
    if mode == "both":
        try:
            shadow = await InProcessTransport(_bearer(headers)).arequest("GET", path, params)
        except Exception as exc:  # the shadow never affects the authoritative read
            logger.warning("pipeline: in-process shadow GET %s raised %s", path, type(exc).__name__, exc_info=True)
            shadow = None
        compare_replies("GET", path, http_reply(r), shadow)
    return r.status_code, body
