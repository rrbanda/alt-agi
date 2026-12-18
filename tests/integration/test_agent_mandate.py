"""Owner mandate: the advisory agent tier is ON in every deployment.

Production refuses to start without a fully configured tier; non-production warns.
The gateway's reachability is observable (cached probe) but never affects /health.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import httpx
import pytest
import pytest_asyncio

from alt_agi import main as main_mod
from alt_agi.agent_tier import gateway
from alt_agi.config import settings
from alt_agi.main import app
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck

HERMES_TOK = "hermes-token-0123456789abcdef"
READ_TOK = "dashboard-token-0123456789abcdef"
ADMIN_TOK = "operator-token-0123456789abcdef"
GATEWAY_KEY = "gw-key-0123456789abcdef-secret"


def _tokens(*, hermes_scopes=("write",), include_hermes=True) -> str:
    entries = [{"name": "dashboard", "token": READ_TOK, "scopes": ["read"]},
               {"name": "operator", "token": ADMIN_TOK, "scopes": ["admin"]}]
    if include_hermes:
        entries.append({"name": "hermes", "token": HERMES_TOK, "scopes": list(hermes_scopes)})
    return json.dumps(entries)


def H(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(autouse=True)
def _reset_gateway():
    gateway.reset()
    yield
    gateway.reset()


def _prod(monkeypatch, **over):
    cfg = {"ENVIRONMENT": "production", "API_TOKENS": _tokens(), "API_TOKEN": "",
           "CORS_ORIGINS": "https://dash.example.com", "PIPELINE_ENABLED": False,
           "AGENT_REQUIRED": None, "AGENT_URL": "http://hermes:8642", "AGENT_API_KEY": GATEWAY_KEY,
           "MCP_ENABLED": None, "AGENT_PRINCIPALS": "hermes"}
    cfg.update(over)
    for k, v in cfg.items():
        monkeypatch.setattr(settings, k, v)


# ── startup validation ───────────────────────────────────────────────────────

def test_agent_required_defaults_to_production(monkeypatch):
    monkeypatch.setattr(settings, "AGENT_REQUIRED", None)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert settings.agent_required is True
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    assert settings.agent_required is False
    monkeypatch.setattr(settings, "AGENT_REQUIRED", True)
    assert settings.agent_required is True


def test_production_accepts_fully_configured_agent_tier(monkeypatch):
    _prod(monkeypatch)
    main_mod._validate_startup_config()  # no exception


@pytest.mark.parametrize("over,match", [
    ({"AGENT_URL": ""}, "ALT_AGI_AGENT_URL is not set"),
    ({"AGENT_API_KEY": ""}, "ALT_AGI_AGENT_API_KEY is not set"),
    ({"AGENT_API_KEY": "placeholder-set-agent-api-key"}, "known default/placeholder"),
    ({"MCP_ENABLED": False}, "MCP is disabled"),
    ({"API_TOKENS": _tokens(include_hermes=False)}, "no ALT_AGI_AGENT_PRINCIPALS principal"),
    ({"API_TOKENS": _tokens(hermes_scopes=("read",))}, "with write scope"),
    ({"API_TOKENS": _tokens(hermes_scopes=("admin",))}, "hold admin scope"),
    ({"AGENT_PRINCIPALS": "someone-else"}, "no ALT_AGI_AGENT_PRINCIPALS principal"),
    ({"AGENT_SCHEDULE": ""}, "AGENT_SCHEDULE is empty"),
    ({"AGENT_SCHEDULE": "session-debrief@10:00"}, "before the 16:00 ET close"),
    ({"AGENT_DAILY_TOKEN_BUDGET": 100_000, "AGENT_MAX_TOKENS_PER_RUN": 500_000},
     "exceeds ALT_AGI_AGENT_DAILY_TOKEN_BUDGET"),
    ({"AGENT_DAILY_TOKEN_BUDGET": -1}, "must be >= 0"),
])
def test_production_refuses_incomplete_agent_tier(monkeypatch, over, match):
    _prod(monkeypatch, **over)
    with pytest.raises(RuntimeError, match=match) as exc:
        main_mod._validate_startup_config()
    assert "agent tier required" in str(exc.value)
    assert GATEWAY_KEY not in str(exc.value) and HERMES_TOK not in str(exc.value)


def test_production_explicit_opt_out_warns_but_starts(monkeypatch, caplog):
    _prod(monkeypatch, AGENT_REQUIRED=False, AGENT_URL="")
    with caplog.at_level(logging.WARNING, logger="alt_agi.main"):
        main_mod._validate_startup_config()
    assert "owner mandate" in caplog.text


def test_non_production_warns_without_refusing(monkeypatch, caplog):
    _prod(monkeypatch, ENVIRONMENT="development", AGENT_URL="", AGENT_API_KEY="")
    with caplog.at_level(logging.WARNING, logger="alt_agi.main"):
        main_mod._validate_startup_config()
    assert "ALT_AGI_AGENT_URL is not set" in caplog.text
    assert "ALT_AGI_AGENT_API_KEY is not set" in caplog.text


# ── gateway probe ────────────────────────────────────────────────────────────

class _Gateway:
    def __init__(self, status: int = 200, fail: bool = False):
        self.status, self.fail, self.calls, self.auth = status, fail, 0, None

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            self.auth = request.headers.get("authorization")
            assert request.url.path == "/v1/models" and request.method == "GET"
            if self.fail:
                raise httpx.ConnectError("connection refused")
            return httpx.Response(self.status, json={"data": [{"id": "hermes-agent"}]})
        return httpx.MockTransport(handler)


async def test_probe_up_sends_key_and_caches(monkeypatch):
    _prod(monkeypatch, ENVIRONMENT="development")
    gw = _Gateway()
    t = gw.transport()
    first = await gateway.probe(transport=t)
    assert first["up"] is True and first["status_code"] == 200
    assert gw.auth == f"Bearer {GATEWAY_KEY}"
    assert GATEWAY_KEY not in json.dumps(first)
    await gateway.probe(transport=t)
    assert gw.calls == 1                        # cached within the TTL
    await gateway.probe(transport=t, force=True)
    assert gw.calls == 2
    from alt_agi.observability import AGENT_GATEWAY_UP
    assert AGENT_GATEWAY_UP._value.get() == 1


@pytest.mark.parametrize("gw", [_Gateway(status=503), _Gateway(fail=True)])
async def test_probe_down_never_raises(monkeypatch, gw):
    _prod(monkeypatch, ENVIRONMENT="development")
    out = await gateway.probe(transport=gw.transport())
    assert out["up"] is False and out["error"]
    from alt_agi.observability import AGENT_GATEWAY_UP
    assert AGENT_GATEWAY_UP._value.get() == 0


async def test_probe_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "AGENT_URL", "")
    out = await gateway.probe()
    assert out == {**out, "configured": False, "up": False}
    assert "AGENT_URL" in out["error"]


# ── status endpoints ─────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def client(monkeypatch):
    _prod(monkeypatch, ENVIRONMENT="development", MCP_ENABLED=True)
    database = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, database.connect)
    set_duck(database)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    database.close()


async def test_health_reports_cached_gateway_state_without_probing(client, monkeypatch):
    calls = []

    async def _no_probe(*a, **k):  # /health must never probe
        calls.append(1)
        raise AssertionError("health probed the gateway")
    monkeypatch.setattr(gateway, "probe", _no_probe)
    r = await client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert r.json()["agent_tier"]["gateway_up"] is None and r.json()["agent_tier"]["configured"] is True
    # a down gateway is reported but alt-agi stays healthy
    gateway.state().cache = {"up": False, "checked_at": "2026-12-16T21:00:00+00:00"}
    gateway.state().cache_mono = time.monotonic()
    body = (await client.get("/health")).json()
    assert body["status"] == "ok" and body["agent_tier"]["gateway_up"] is False
    assert not calls


async def test_agent_status_read_scope(client):
    gateway.state().cache = {"configured": True, "up": True, "status_code": 200, "latency_ms": 3,
                      "error": None, "checked_at": "2026-12-16T21:00:00+00:00"}
    gateway.state().cache_mono = time.monotonic()
    assert (await client.get("/v1/agent/status")).status_code == 401
    r = await client.get("/v1/agent/status", headers=H(READ_TOK))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["configured"] is True and body["mcp_enabled"] is True and body["advisory_only"] is True
    assert body["gateway"]["up"] is True and body["agent_principals"] == ["hermes"]
    assert GATEWAY_KEY not in r.text
