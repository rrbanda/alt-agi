"""Behaviour pinning for alt_agi.adapters.backend.BackendAdapter (no network: MockTransport)."""
from __future__ import annotations

import httpx
import pytest

from alt_agi.adapters import backend as backend_mod
from alt_agi.adapters.backend import BackendAdapter, BackendUnavailableError


def _install(monkeypatch, handler):
    calls: list[httpx.Request] = []
    real = httpx.AsyncClient

    def wrapped(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(wrapped)
        return real(*args, **kwargs)

    monkeypatch.setattr(backend_mod.httpx, "AsyncClient", factory)
    return calls


def test_constructor_defaults_from_settings(monkeypatch):
    monkeypatch.setattr(backend_mod.settings, "BACKEND_BASE_URL", "http://b:8000/")
    monkeypatch.setattr(backend_mod.settings, "BACKEND_READ_TOKEN", "tok")
    monkeypatch.setattr(backend_mod.settings, "HTTP_TIMEOUT_SECONDS", 7.0)
    a = BackendAdapter()
    assert a._base == "http://b:8000" and a._token == "tok" and a._timeout == 7.0
    assert a._headers() == {"Accept": "application/json", "X-API-Key": "tok"}


def test_headers_without_token(monkeypatch):
    monkeypatch.setattr(backend_mod.settings, "BACKEND_READ_TOKEN", "")
    assert BackendAdapter(base_url="http://b")._headers() == {"Accept": "application/json"}


async def test_unconfigured_base_url_raises(monkeypatch):
    monkeypatch.setattr(backend_mod.settings, "BACKEND_BASE_URL", "")
    with pytest.raises(BackendUnavailableError, match="not configured"):
        await BackendAdapter().capabilities()
    assert await BackendAdapter().is_available() is False


@pytest.mark.parametrize("status,match", [
    (429, "rate-limited"), (500, "server error"), (503, "server error"),
    (401, "authentication failed"), (403, "authentication failed"),
])
async def test_error_statuses_map_to_unavailable(monkeypatch, status, match):
    _install(monkeypatch, lambda req: httpx.Response(status, json={}))
    with pytest.raises(BackendUnavailableError, match=match):
        await BackendAdapter(base_url="http://b", read_token="t").current_session()


async def test_404_raises_http_status_error(monkeypatch):
    _install(monkeypatch, lambda req: httpx.Response(404, json={}))
    with pytest.raises(httpx.HTTPStatusError):
        await BackendAdapter(base_url="http://b", read_token="t").get_snapshot("x")


async def test_paths_params_and_auth_header(monkeypatch):
    calls = _install(monkeypatch, lambda req: httpx.Response(200, json={"ok": req.url.path}))
    a = BackendAdapter(base_url="http://b/", read_token="t")
    assert await a.capabilities() == {"ok": "/api/v1/intelligence-export/capabilities"}
    assert await a.current_session() == {"ok": "/api/v1/intelligence-export/sessions/current"}
    assert await a.get_executions("s1") == {"ok": "/api/v1/intelligence-export/executions"}
    assert await a.get_performance("s1") == {"ok": "/api/v1/intelligence-export/performance"}
    assert await a.get_decisions("s1") == {"ok": "/api/v1/intelligence-export/decisions"}
    assert await a.get_signals("s1") == {"ok": "/api/v1/intelligence-export/signals"}
    assert await a.get_snapshot("snap-1") == {"ok": "/api/v1/intelligence-export/snapshots/snap-1"}
    assert all(c.headers["X-API-Key"] == "t" for c in calls)
    assert all(c.url.params.get("session_id") == "s1" for c in calls[2:6])
    assert await a.is_available() is True


async def test_list_snapshots_params_and_items(monkeypatch):
    calls = _install(monkeypatch, lambda req: httpx.Response(200, json={"items": [{"snapshot_id": "a"}]}))
    a = BackendAdapter(base_url="http://b", read_token="t")
    assert await a.list_snapshots() == [{"snapshot_id": "a"}]
    assert dict(calls[-1].url.params) == {"limit": "20", "offset": "0"}
    await a.list_snapshots(snapshot_type="CANDIDATES", session_date="2026-12-16", limit=5, offset=2)
    assert dict(calls[-1].url.params) == {"limit": "5", "offset": "2", "snapshot_type": "CANDIDATES",
                                          "session_date": "2026-12-16"}


async def test_list_snapshots_missing_items_is_empty(monkeypatch):
    _install(monkeypatch, lambda req: httpx.Response(200, json={}))
    assert await BackendAdapter(base_url="http://b", read_token="t").list_snapshots() == []


async def test_import_snapshots_skips_missing_ids_and_failed_fetches(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("/snapshots"):
            return httpx.Response(200, json={"items": [
                {"snapshot_id": "ok-1"}, {"no_id": True}, {"snapshot_id": "bad"}, {"snapshot_id": "ok-2"}]})
        if path.endswith("/bad"):
            return httpx.Response(500)
        return httpx.Response(200, json={"snapshot_id": path.rsplit("/", 1)[1], "full": True})

    _install(monkeypatch, handler)
    out = await BackendAdapter(base_url="http://b", read_token="t").import_snapshots(
        snapshot_type="CANDIDATES", session_date="2026-12-16")
    assert out == [{"snapshot_id": "ok-1", "full": True}, {"snapshot_id": "ok-2", "full": True}]


async def test_is_available_false_on_transport_error(monkeypatch):
    def boom(req):
        raise httpx.ConnectError("down", request=req)

    _install(monkeypatch, boom)
    assert await BackendAdapter(base_url="http://b", read_token="t").is_available() is False
