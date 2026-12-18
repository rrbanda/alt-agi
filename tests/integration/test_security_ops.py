"""Security / ops hardening — scoped auth, kill switch persistence, audit, startup safety,
X-Request-ID validation, /metrics protection, provider rate limits."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")

from alt_agi import main as main_mod  # noqa: E402
from alt_agi.api import auth as auth_mod  # noqa: E402
from alt_agi.api import ratelimit  # noqa: E402
from alt_agi.api.auth import required_scope  # noqa: E402
from alt_agi.api.risk import load_halt_state  # noqa: E402
from alt_agi.config import settings  # noqa: E402
from alt_agi.main import app  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402

READ_TOK = "read-token-0123456789abcdef"
WRITE_TOK = "write-token-0123456789abcdef"
ADMIN_TOK = "admin-token-0123456789abcdef"
LEGACY_TOK = "legacy-token-0123456789abcdef"

TOKENS_JSON = json.dumps([
    {"name": "dashboard", "token": READ_TOK, "scopes": ["read"]},
    {"name": "hermes", "token_sha256": hashlib.sha256(WRITE_TOK.encode()).hexdigest(), "scopes": ["write"]},
    {"name": "operator", "token": ADMIN_TOK, "scopes": ["admin"]},
])


def H(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def scoped(monkeypatch):
    """Switch auth on (development env) with scoped + legacy tokens."""
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "API_TOKENS", TOKENS_JSON)
    monkeypatch.setattr(settings, "API_TOKEN", LEGACY_TOK)
    ratelimit.reset()
    yield
    ratelimit.reset()


@pytest_asyncio.fixture
async def client():
    db = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    db.close()


# ── Scope policy ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("method,path,scope", [
    ("GET", "/v1/intelligence", "read"),
    ("GET", "/v1/skills", "read"),
    ("GET", "/metrics", "read"),
    ("POST", "/v1/analytics/performance", "read"),
    ("POST", "/v1/intelligence", "write"),
    ("POST", "/v1/snapshots", "write"),
    ("POST", "/v1/experiments", "write"),
    ("POST", "/v1/experiments/x/results", "write"),
    ("PUT", "/v1/experiments/catalog", "write"),
    ("POST", "/v1/experiments/claim", "write"),
    ("POST", "/v1/experiments/x/runner-result", "write"),
    ("POST", "/v1/experiments/x/promotion-pr", "write"),
    ("POST", "/v1/experiments/x/promotion-status", "write"),
    ("POST", "/v1/experiments/x/promotion", "admin"),
    ("GET", "/v1/experiments/promotions", "read"),
    ("POST", "/v1/db/purge", "admin"),
    ("POST", "/v1/db/checkpoint", "admin"),
    ("POST", "/v1/db/backup", "admin"),
    ("POST", "/v1/quarantine/snapshots/abc", "admin"),
    ("POST", "/v1/pipeline/trigger", "admin"),
    ("POST", "/v1/risk/halt", "admin"),
    ("POST", "/v1/risk/reinstate", "admin"),
    ("POST", "/v1/import/backend", "admin"),
    ("GET", "/v1/audit/admin", "admin"),
    ("GET", "/v1/db/backups", "admin"),
])
def test_required_scope_policy(method, path, scope):
    assert required_scope(method, path) == scope


async def test_scoped_tokens_enforced(client, scoped):
    assert (await client.get("/v1/intelligence")).status_code == 401
    assert (await client.get("/v1/intelligence", headers=H("nope-nope-nope-nope"))).status_code == 401
    assert (await client.get("/v1/intelligence", headers=H(READ_TOK))).status_code == 200
    # read cannot write
    r = await client.post("/v1/experiments", json={}, headers=H(READ_TOK))
    assert r.status_code == 403
    assert r.json()["detail"] == {"error": "INSUFFICIENT_SCOPE", "required_scope": "write",
                                  "principal": "dashboard"}
    # write (sha256-configured) can read and write but not admin
    assert (await client.get("/v1/skills", headers=H(WRITE_TOK))).status_code == 200
    r = await client.post("/v1/db/checkpoint", headers=H(WRITE_TOK))
    assert r.status_code == 403
    # admin can do everything
    assert (await client.post("/v1/db/checkpoint", headers=H(ADMIN_TOK))).status_code == 200
    # legacy token keeps full access
    assert (await client.post("/v1/db/checkpoint", headers=H(LEGACY_TOK))).status_code == 200


async def test_analytics_allowed_for_read_scope(client, scoped):
    r = await client.post("/v1/analytics/portfolio", json={"positions": []}, headers=H(READ_TOK))
    assert r.status_code != 403


async def test_skills_endpoint_requires_auth(client, scoped):
    assert (await client.get("/v1/skills")).status_code == 401
    assert (await client.get("/health")).status_code == 200  # health stays open


def test_principal_attached_and_constant_time_compare(monkeypatch):
    monkeypatch.setattr(settings, "API_TOKENS", TOKENS_JSON)
    monkeypatch.setattr(settings, "API_TOKEN", "")
    p = auth_mod.authenticate(WRITE_TOK)
    assert p.name == "hermes" and p.has("read") and p.has("write") and not p.has("admin")
    assert auth_mod.authenticate(WRITE_TOK + "x") is None
    calls = []
    from alt_agi.services import principals as principals_mod  # authenticate() lives here

    real = principals_mod.hmac.compare_digest
    monkeypatch.setattr(principals_mod.hmac, "compare_digest", lambda a, b: calls.append(1) or real(a, b))
    auth_mod.authenticate(READ_TOK)  # first entry matches, but every entry is still compared
    assert len(calls) == 3


@pytest.mark.parametrize("raw,msg", [
    ("not json", "not valid JSON"),
    ('{"a":1}', "must be a JSON list"),
    ('[{"name":"x","token":"0123456789abcdefg","scopes":["root"]}]', "scopes"),
    ('[{"name":"x","scopes":["read"]}]', "exactly one"),
    ('[{"name":"x","token":"short","scopes":["read"]}]', ">= 16"),
    ('[{"name":"x","token_sha256":"abcd","scopes":["read"]}]', "64 hex"),
])
def test_invalid_token_config_rejected(monkeypatch, raw, msg):
    monkeypatch.setattr(settings, "API_TOKENS", raw)
    with pytest.raises(auth_mod.TokenConfigError, match=msg):
        auth_mod.configured_tokens()


# ── Kill switch ──────────────────────────────────────────────────────────────

async def test_halt_requires_admin_and_records_principal(client, scoped):
    r = await client.post("/v1/risk/halt", json={"halt": True, "reason": "VIX", "set_by": "spoof"},
                          headers=H(WRITE_TOK))
    assert r.status_code == 403
    assert (await client.get("/v1/risk/status", headers=H(READ_TOK))).json()["trading_allowed"] is True

    r = await client.post("/v1/risk/halt", json={"halt": True, "reason": "VIX spike", "set_by": "spoof"},
                          headers=H(ADMIN_TOK))
    assert r.status_code == 200
    assert r.json()["trading_allowed"] is False
    assert r.json()["set_by"] == "operator"   # body set_by is ignored

    st = (await client.get("/v1/risk/status", headers=H(READ_TOK))).json()
    assert st["trading_allowed"] is False
    assert st["halt_reason"] == "VIX spike"
    assert st["set_by"] == "operator"

    r = await client.post("/v1/risk/reinstate", headers=H(LEGACY_TOK))
    assert r.status_code == 200 and r.json()["trading_allowed"] is True
    assert r.json()["set_by"] == "legacy-api-token"

    ev = (await client.get("/v1/risk/halt-events", headers=H(READ_TOK))).json()["items"]
    assert [(e["action"], e["actor"]) for e in ev] == [("REINSTATE", "legacy-api-token"),
                                                       ("HALT", "operator")]


async def test_halt_survives_restart(tmp_path):
    path = str(tmp_path / "halt.duckdb")
    db = DuckDatabase(path)
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    from alt_agi.storage.ops_store import OpsRepo
    await OpsRepo(db).set_halt(halt=True, reason="restart test", actor="operator")
    db.close()

    db2 = DuckDatabase(path)  # simulated process restart
    await asyncio.get_event_loop().run_in_executor(None, db2.connect)
    set_duck(db2)
    state = await load_halt_state(db2, force=True)
    assert state["trading_allowed"] is False
    assert state["halt_reason"] == "restart test"
    assert state["set_by"] == "operator"
    db2.close()


async def test_status_returns_503_when_state_unreadable(client, monkeypatch):
    from alt_agi.storage import ops_store

    async def boom(self, scope="global"):
        raise RuntimeError("db gone")
    monkeypatch.setattr(ops_store.OpsRepo, "get_halt_state", boom)
    r = await client.get("/v1/risk/status")
    assert r.status_code == 503


# ── Admin audit log ──────────────────────────────────────────────────────────

async def test_admin_actions_audited_including_denials(client, scoped):
    await client.post("/v1/db/purge?dry_run=true", headers=H(ADMIN_TOK))
    await client.post("/v1/risk/halt", json={"halt": True, "reason": "audit me"}, headers=H(WRITE_TOK))
    await client.post("/v1/db/checkpoint")  # unauthenticated
    # Non-admin calls are not audited
    await client.get("/v1/intelligence", headers=H(READ_TOK))

    r = await client.get("/v1/audit/admin", headers=H(READ_TOK))
    assert r.status_code == 403
    items = (await client.get("/v1/audit/admin", headers=H(ADMIN_TOK))).json()["items"]
    rows = [(i["path"], i["actor"], i["outcome"], i["status_code"]) for i in reversed(items)]
    assert rows[:3] == [
        ("/v1/db/purge", "operator", "ALLOWED", 200),
        ("/v1/risk/halt", "hermes", "DENIED", 403),
        ("/v1/db/checkpoint", "unknown", "DENIED", 401),
    ]
    oldest = items[-1]
    assert oldest["params"]["query"] == {"dry_run": "true"}
    halt_row = next(i for i in items if i["path"] == "/v1/risk/halt")
    assert halt_row["params"]["body"] == {"halt": True, "reason": "audit me"}
    assert all(i["path"] != "/v1/intelligence" for i in items)


# ── Startup safety ───────────────────────────────────────────────────────────

def _prod(monkeypatch, *, tokens="", legacy="", cors=""):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "API_TOKENS", tokens)
    monkeypatch.setattr(settings, "API_TOKEN", legacy)
    monkeypatch.setattr(settings, "CORS_ORIGINS", cors)
    monkeypatch.setattr(settings, "PIPELINE_ENABLED", False)   # hermetic vs. a local .env
    # The mandatory-agent-tier checks have their own tests (test_agent_mandate.py).
    monkeypatch.setattr(settings, "AGENT_REQUIRED", False)


def test_production_refuses_empty_token(monkeypatch):
    _prod(monkeypatch)
    with pytest.raises(RuntimeError, match="no API token configured"):
        main_mod._validate_startup_config()


def test_production_refuses_cors_wildcard(monkeypatch):
    _prod(monkeypatch, tokens=TOKENS_JSON, cors="*")
    with pytest.raises(RuntimeError, match='CORS_ORIGINS="\\*"'):
        main_mod._validate_startup_config()
    _prod(monkeypatch, tokens=TOKENS_JSON, cors="https://a.example, *")
    with pytest.raises(RuntimeError, match="CORS"):
        main_mod._validate_startup_config()


def test_production_refuses_known_default_token(monkeypatch):
    _prod(monkeypatch, legacy="altagi-dev-token")
    with pytest.raises(RuntimeError, match="legacy-api-token"):
        main_mod._validate_startup_config()


def test_production_accepts_safe_config(monkeypatch):
    _prod(monkeypatch, tokens=TOKENS_JSON, cors="https://dash.example.com")
    main_mod._validate_startup_config()  # no exception


def test_invalid_rate_limit_rejected(monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_MARKET_DATA", "lots")
    with pytest.raises(RuntimeError, match="RATE_LIMIT_MARKET_DATA"):
        main_mod._validate_startup_config()


# ── X-Request-ID ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("given,echoed", [
    ("abc-123_x.y:z", True),
    ("a" * 64, True),
    ("a" * 65, False),
    ("bad id with spaces", False),
    ("inject\x1b[31mred", False),
    ("<script>", False),
])
async def test_request_id_validation(client, given, echoed):
    r = await client.get("/health", headers={"X-Request-ID": given})
    rid = r.headers["X-Request-ID"]
    if echoed:
        assert rid == given
    else:
        assert rid != given and len(rid) == 16 and rid.isalnum()


# ── /metrics ─────────────────────────────────────────────────────────────────

async def test_metrics_requires_read_scope(client, scoped):
    assert (await client.get("/metrics")).status_code == 401
    r = await client.get("/metrics", headers=H(READ_TOK))
    assert r.status_code == 200
    assert "http_request" in r.text


# ── Rate limits ──────────────────────────────────────────────────────────────

def _no_network(monkeypatch):
    from alt_agi.api import market_data

    from alt_agi.adapters import econ_calendar

    monkeypatch.setattr(econ_calendar, "fetch_all_macro", lambda: [])
    assert market_data  # endpoint resolves the adapter at call time


async def test_market_data_rate_limited_per_principal(client, scoped, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_MARKET_DATA", "2/minute")
    _no_network(monkeypatch)
    url = "/v1/market-data/economic-calendar"
    codes = [(await client.get(url, headers=H(READ_TOK))).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    r = await client.get(url, headers=H(READ_TOK))
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    assert r.json()["detail"]["bucket"] == "market-data"
    # A different principal has its own budget
    assert (await client.get(url, headers=H(WRITE_TOK))).status_code != 429
    # Unauthenticated requests are rejected before consuming budget
    assert (await client.get(url)).status_code == 401


async def test_rate_limit_off_switch(client, scoped, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_MARKET_DATA", "1/minute")
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    _no_network(monkeypatch)
    url = "/v1/market-data/economic-calendar"
    codes = [(await client.get(url, headers=H(READ_TOK))).status_code for _ in range(3)]
    assert codes == [200, 200, 200]


async def test_heavy_analytics_only_limits_performance(client, scoped, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_HEAVY_ANALYTICS", "1/minute")
    body = {"trades": []}
    first = await client.post("/v1/analytics/performance", json=body, headers=H(READ_TOK))
    second = await client.post("/v1/analytics/performance", json=body, headers=H(READ_TOK))
    assert first.status_code != 429 and second.status_code == 429
    # other analytics endpoints are not limited
    for _ in range(3):
        r = await client.post("/v1/analytics/portfolio", json={"positions": []}, headers=H(READ_TOK))
        assert r.status_code != 429


async def test_lifespan_restores_halt_from_disk(tmp_path, monkeypatch):
    """Full app startup against a DB file that was halted before the 'restart'."""
    path = str(tmp_path / "life.duckdb")
    pre = DuckDatabase(path)
    pre.connect()
    from alt_agi.storage.ops_store import OpsRepo
    set_duck(pre)
    await OpsRepo(pre).set_halt(halt=True, reason="pre-restart halt", actor="operator")
    pre.close()

    monkeypatch.setattr(settings, "DB_PATH", path)
    monkeypatch.setattr(settings, "BACKUP_DIR", str(tmp_path / "b"))
    monkeypatch.setattr(settings, "BACKUP_SCHEDULE_ENABLED", True)
    monkeypatch.setattr(settings, "PIPELINE_ENABLED", False)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            st = (await c.get("/v1/risk/status")).json()
    assert st["trading_allowed"] is False
    assert st["halt_reason"] == "pre-restart halt"


# ── Pipeline token validation (production) ───────────────────────────────────

_PIPE_TOK = "pipeline-token-0123456789abcdef"


@pytest.mark.parametrize("entry,pipeline_token,match", [
    (None, "", "no pipeline token is set"),
    (None, "unknown-token-0123456789abcdef", "matches no configured API token"),
    ({"name": "pipeline", "token": _PIPE_TOK, "scopes": ["read"]}, _PIPE_TOK, "lacks write scope"),
    ({"name": "worker", "token": _PIPE_TOK, "scopes": ["write"]}, _PIPE_TOK, "DETERMINISTIC_PRODUCERS"),
])
def test_production_pipeline_requires_deterministic_write_token(monkeypatch, entry, pipeline_token, match):
    tokens = json.loads(TOKENS_JSON) + ([entry] if entry else [])
    _prod(monkeypatch, tokens=json.dumps(tokens), cors="https://dash.example.com")
    monkeypatch.setattr(settings, "PIPELINE_ENABLED", True)
    monkeypatch.setattr(settings, "PIPELINE_API_TOKEN", pipeline_token)
    monkeypatch.setattr(settings, "DETERMINISTIC_PRODUCERS", "pipeline")
    with pytest.raises(RuntimeError, match=match) as exc:
        main_mod._validate_startup_config()
    assert _PIPE_TOK not in str(exc.value)


def test_production_pipeline_accepts_deterministic_write_token(monkeypatch):
    tokens = json.loads(TOKENS_JSON) + [{"name": "pipeline", "token": _PIPE_TOK, "scopes": ["write"]}]
    _prod(monkeypatch, tokens=json.dumps(tokens), cors="https://dash.example.com")
    monkeypatch.setattr(settings, "PIPELINE_ENABLED", True)
    monkeypatch.setattr(settings, "PIPELINE_API_TOKEN", _PIPE_TOK)
    monkeypatch.setattr(settings, "DETERMINISTIC_PRODUCERS", "pipeline")
    main_mod._validate_startup_config()  # no exception


def test_invalid_pipeline_environments_refused(monkeypatch):
    monkeypatch.setattr(settings, "PIPELINE_ENVIRONMENTS", "paper,staging")
    with pytest.raises(RuntimeError, match="PIPELINE_ENVIRONMENTS"):
        main_mod._validate_startup_config()


def test_pipeline_environments_outside_principal_scope_warn(monkeypatch, caplog):
    import logging
    tokens = json.loads(TOKENS_JSON) + [{"name": "pipeline", "token": _PIPE_TOK, "scopes": ["write"],
                                         "environments": ["paper"]}]
    _prod(monkeypatch, tokens=json.dumps(tokens), cors="https://dash.example.com")
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "PIPELINE_ENABLED", True)
    monkeypatch.setattr(settings, "PIPELINE_API_TOKEN", _PIPE_TOK)
    monkeypatch.setattr(settings, "PIPELINE_ENVIRONMENTS", "paper,live")
    with caplog.at_level(logging.WARNING, logger="alt_agi.main"):
        main_mod._validate_startup_config()
    assert "restricted to ['paper']" in caplog.text and _PIPE_TOK not in caplog.text
    caplog.clear()
    monkeypatch.setattr(settings, "PIPELINE_ENVIRONMENTS", "paper")
    with caplog.at_level(logging.WARNING, logger="alt_agi.main"):
        main_mod._validate_startup_config()
    assert "restricted to" not in caplog.text
