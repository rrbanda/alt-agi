"""Ops alerts API: Alertmanager webhook, worker alerts, GET /v1/ops/alerts, SSE, auth
confinement of the monitoring role, purge retention, metrics and migration 18."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import pytest_asyncio

from alt_agi import events as event_bus
from alt_agi import observability
from alt_agi.config import settings
from alt_agi.main import _experiment_role_problems, app
from alt_agi.ops import alerts as alerts_mod
from alt_agi.storage.duckdb_database import LATEST_SCHEMA_VERSION, DuckDatabase, set_duck

MON_TOK = "monitoring-token-0123456789abcdef"
WORKER_TOK = "orb-worker-token-0123456789abcdef"
READ_TOK = "dashboard-token-0123456789abcdef"
PAPER_TOK = "alt-ui-token-0123456789abcdef"
WRITER_TOK = "writer-token-0123456789abcdef"
ADMIN_TOK = "operator-token-0123456789abcdef"
HERMES_TOK = "hermes-token-0123456789abcdef"
TOKENS = [
    {"name": "monitoring", "token": MON_TOK, "scopes": ["write"]},
    {"name": "orb-worker", "token": WORKER_TOK, "scopes": ["write"]},
    {"name": "orb-worker-paper", "token": "orb-paper-token-0123456789abcdef", "scopes": ["write"],
     "environments": ["paper"]},
    {"name": "dashboard", "token": READ_TOK, "scopes": ["read"]},
    {"name": "alt-ui", "token": PAPER_TOK, "scopes": ["read"], "environments": ["paper"]},
    {"name": "writer", "token": WRITER_TOK, "scopes": ["write"]},
    {"name": "operator", "token": ADMIN_TOK, "scopes": ["admin"]},
    {"name": "hermes", "token": HERMES_TOK, "scopes": ["write"]},
]


def H(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(autouse=True)
def auth_on(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(TOKENS))
    monkeypatch.setattr(settings, "API_TOKEN", "")
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes")
    monkeypatch.setattr(settings, "MONITORING_PRINCIPALS", "monitoring")
    monkeypatch.setattr(settings, "WORKER_ALERT_PRINCIPALS", "orb-worker")
    monkeypatch.setattr(settings, "METRICS_PUBLIC", False)
    monkeypatch.setattr(settings, "WORKER_ALERT_TTL_MINUTES", 60)
    monkeypatch.setattr(settings, "MONITORING_HEARTBEAT_STALE_SECONDS", 600)
    from alt_agi.api import ratelimit
    ratelimit.reset()


@pytest_asyncio.fixture
async def db():
    database = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, database.connect)
    set_duck(database)
    yield database
    database.close()


@pytest_asyncio.fixture
async def client(db):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


def am_payload(status="firing", alertname="AltAgiFreshnessMissing", fp="fp1", severity="warning",
               ends="0001-01-01T00:00:00Z", **labels) -> dict:
    return {
        "version": "4", "groupKey": f'{{}}:{{alertname="{alertname}"}}', "status": status,
        "receiver": "alt-agi", "groupLabels": {"alertname": alertname},
        "commonLabels": {"alertname": alertname}, "commonAnnotations": {},
        "externalURL": "http://alertmanager:9093", "truncatedAlerts": 0,
        "alerts": [{
            "status": status,
            "labels": {"alertname": alertname, "severity": severity, "instance": "alt-agi:8090", **labels},
            "annotations": {"summary": f"{alertname} summary", "description": "d"},
            "startsAt": "2026-12-17T13:00:00Z", "endsAt": ends,
            "generatorURL": "http://prometheus:9090/graph", "fingerprint": fp,
        }],
    }


def worker_payload(event="reconcile_stuck", message="reconciliation loop stuck", severity="critical",
                   env="paper", **fields) -> dict:
    detail = " ".join(f"{k}={v}" for k, v in sorted(fields.items()))
    text = f"[{severity.upper()}] altoguarda/{env} {event}: {message}" + (f" ({detail})" if detail else "")
    return {"text": text, "event": event, "severity": severity, "environment": env,
            **{k: str(v) for k, v in fields.items()}}


# ── Alertmanager ─────────────────────────────────────────────────────────────

async def test_alertmanager_firing_then_resolved(client):
    q = event_bus.subscribe(strategy_id="ALT-ORB-01", event_types=["ops_alert"])
    try:
        r = await client.post("/v1/ops/alerts/webhook", json=am_payload(), headers=H(MON_TOK))
        assert r.status_code == 200, r.text
        assert r.json()["changed"] == 1
        ev = q.get_nowait()
        assert ev["type"] == "ops_alert" and ev["strategy_id"] is None
        assert ev["data"]["status"] == "firing" and ev["data"]["fingerprint"] == "alertmanager:fp1"

        # Repeat notification (repeat_interval): stored, but no new SSE event.
        r = await client.post("/v1/ops/alerts/webhook", json=am_payload(), headers=H(MON_TOK))
        assert r.json()["changed"] == 0
        assert q.empty()

        body = (await client.get("/v1/ops/alerts", headers=H(READ_TOK))).json()
        assert [a["fingerprint"] for a in body["alerts"]] == ["alertmanager:fp1"]
        a = body["alerts"][0]
        assert a["severity"] == "warning" and a["notification_count"] == 2
        assert a["labels"]["instance"] == "alt-agi:8090"
        assert a["summary"] == "AltAgiFreshnessMissing summary"
        assert body["counts"]["firing_by_severity"] == {"warning": 1}

        r = await client.post("/v1/ops/alerts/webhook", headers=H(MON_TOK),
                              json=am_payload(status="resolved", ends="2026-12-17T13:30:00Z"))
        assert r.json()["changed"] == 1
        assert q.get_nowait()["data"]["status"] == "resolved"
    finally:
        event_bus.unsubscribe(q)

    assert (await client.get("/v1/ops/alerts", headers=H(READ_TOK))).json()["alerts"] == []
    resolved = (await client.get("/v1/ops/alerts?status=resolved", headers=H(READ_TOK))).json()
    assert resolved["alerts"][0]["ends_at"].startswith("2026-12-17T13:30")
    assert len((await client.get("/v1/ops/alerts?status=all", headers=H(READ_TOK))).json()["alerts"]) == 1
    assert observability.OPS_ALERTS_FIRING.labels(severity="warning")._value.get() == 0


async def test_alertmanager_invalid_payload_422(client):
    bad = am_payload()
    bad["version"] = "3"
    assert (await client.post("/v1/ops/alerts/webhook", json=bad, headers=H(MON_TOK))).status_code == 422
    bad = am_payload()
    del bad["alerts"][0]["labels"]["alertname"]
    assert (await client.post("/v1/ops/alerts/webhook", json=bad, headers=H(MON_TOK))).status_code == 422


async def test_severity_and_since_filters(client):
    await client.post("/v1/ops/alerts/webhook", json=am_payload(fp="a", severity="critical"), headers=H(MON_TOK))
    await client.post("/v1/ops/alerts/webhook", json=am_payload(fp="b", alertname="Other"), headers=H(MON_TOK))
    body = (await client.get("/v1/ops/alerts?severity=critical", headers=H(READ_TOK))).json()
    assert [a["fingerprint"] for a in body["alerts"]] == ["alertmanager:a"]
    assert body["counts"]["firing_total"] == 2
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    r = await client.get("/v1/ops/alerts", params={"since": future}, headers=H(READ_TOK))
    assert r.json()["alerts"] == []
    r = await client.get("/v1/ops/alerts", params={"since": "2026-12-17T10:00:00"}, headers=H(READ_TOK))
    assert r.status_code == 422


# ── Watchdog heartbeat ───────────────────────────────────────────────────────

async def test_watchdog_updates_heartbeat_not_alerts(client, db, monkeypatch):
    body = (await client.get("/v1/ops/alerts", headers=H(READ_TOK))).json()
    assert body["monitoring"]["status"] == "never" and body["monitoring"]["healthy"] is False

    r = await client.post("/v1/ops/alerts/webhook", headers=H(MON_TOK),
                          json=am_payload(alertname="Watchdog", fp="wd", severity="none"))
    assert r.json()["heartbeats"] == 1 and r.json()["stored"] == 0
    body = (await client.get("/v1/ops/alerts?status=all", headers=H(READ_TOK))).json()
    assert body["alerts"] == []
    assert body["monitoring"]["status"] == "ok" and body["monitoring"]["healthy"] is True
    assert 0 <= observability._monitoring_heartbeat_age() < 60

    # Stale once the heartbeat is older than MONITORING_HEARTBEAT_STALE_SECONDS.
    await db.run_async(lambda: db._db.execute(
        "UPDATE ops_monitoring_heartbeat SET heartbeat_at = now() - INTERVAL 11 MINUTE"))
    body = (await client.get("/v1/ops/alerts", headers=H(READ_TOK))).json()
    assert body["monitoring"]["status"] == "stale" and body["monitoring"]["healthy"] is False
    assert observability._monitoring_heartbeat_age() > 600
    n = await db.run_async(lambda: db._db.execute("SELECT count(*) FROM ops_alert_events").fetchone()[0])
    assert n == 1


# ── Worker alerts ────────────────────────────────────────────────────────────

async def test_worker_alert_dedupe_and_ttl(client, monkeypatch):
    q = event_bus.subscribe(event_types=["ops_alert"])
    try:
        p = worker_payload(symbol="NVDA")
        r = await client.post("/v1/ops/alerts/worker", json=p, headers=H(WORKER_TOK))
        assert r.status_code == 200, r.text
        first = r.json()
        assert first["status"] == "firing" and first["deduplicated"] is False
        assert q.get_nowait()["data"]["environment"] == "paper"

        r = await client.post("/v1/ops/alerts/worker", json=p, headers=H(WORKER_TOK))
        assert r.json()["deduplicated"] is True and r.json()["fingerprint"] == first["fingerprint"]
        assert q.empty()

        alerts = (await client.get("/v1/ops/alerts", headers=H(READ_TOK))).json()["alerts"]
        assert len(alerts) == 1 and alerts[0]["notification_count"] == 2
        assert alerts[0]["alertname"] == "reconcile_stuck" and alerts[0]["labels"]["symbol"] == "NVDA"
        assert alerts[0]["annotations"]["message"] == "reconciliation loop stuck"

        # A different symbol is a different alert.
        await client.post("/v1/ops/alerts/worker", json=worker_payload(symbol="AMD"), headers=H(WORKER_TOK))
        q.get_nowait()

        # TTL passes without a repeat → auto-resolved (and an SSE resolve event).
        later = datetime.now(timezone.utc) + timedelta(minutes=61)
        monkeypatch.setattr(alerts_mod, "_now", lambda: later)
        body = (await client.get("/v1/ops/alerts", headers=H(READ_TOK))).json()
        assert body["alerts"] == [] and body["counts"]["firing_total"] == 0
        statuses = {q.get_nowait()["data"]["status"], q.get_nowait()["data"]["status"]}
        assert statuses == {"resolved"}

        # Repeated after resolution → fires again.
        r = await client.post("/v1/ops/alerts/worker", json=p, headers=H(WORKER_TOK))
        assert r.json()["status"] == "firing" and r.json()["deduplicated"] is False
        assert q.get_nowait()["data"]["status"] == "firing"
    finally:
        event_bus.unsubscribe(q)


async def test_worker_alert_repeat_extends_ttl(client, monkeypatch):
    p = worker_payload()
    t0 = datetime.now(timezone.utc)
    await client.post("/v1/ops/alerts/worker", json=p, headers=H(WORKER_TOK))
    monkeypatch.setattr(alerts_mod, "_now", lambda: t0 + timedelta(minutes=50))
    r = await client.post("/v1/ops/alerts/worker", json=p, headers=H(WORKER_TOK))
    assert r.json()["deduplicated"] is True
    monkeypatch.setattr(alerts_mod, "_now", lambda: t0 + timedelta(minutes=70))
    assert len((await client.get("/v1/ops/alerts", headers=H(READ_TOK))).json()["alerts"]) == 1


async def test_environment_restricted_principal_sees_neutral_and_own(client):
    await client.post("/v1/ops/alerts/worker", json=worker_payload(env="live", event="live_evt"),
                      headers=H(WORKER_TOK))
    await client.post("/v1/ops/alerts/worker", json=worker_payload(env="paper", event="paper_evt"),
                      headers=H(WORKER_TOK))
    await client.post("/v1/ops/alerts/webhook", json=am_payload(fp="n", environment="production"),
                      headers=H(MON_TOK))
    names = {a["alertname"] for a in (await client.get("/v1/ops/alerts", headers=H(PAPER_TOK))).json()["alerts"]}
    assert names == {"paper_evt", "AltAgiFreshnessMissing"}
    names = {a["alertname"] for a in (await client.get("/v1/ops/alerts", headers=H(READ_TOK))).json()["alerts"]}
    assert names == {"paper_evt", "live_evt", "AltAgiFreshnessMissing"}

    from alt_agi.api.auth import authenticate
    from alt_agi.api.session import sse_event_visible
    paper_ui = authenticate(PAPER_TOK)
    assert not sse_event_visible(paper_ui, {"data": {"status": "firing", "environment": "live"}})
    assert sse_event_visible(paper_ui, {"data": {"status": "firing"}})


async def test_paper_restricted_worker_cannot_tag_live(client, monkeypatch):
    monkeypatch.setattr(settings, "WORKER_ALERT_PRINCIPALS", "orb-worker,orb-worker-paper")
    tok = "orb-paper-token-0123456789abcdef"
    r = await client.post("/v1/ops/alerts/worker", json=worker_payload(env="live"), headers=H(tok))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "ENVIRONMENT_FORBIDDEN"
    r = await client.post("/v1/ops/alerts/worker", json=worker_payload(env="paper"), headers=H(tok))
    assert r.status_code == 200


async def test_session_today_has_alerts_block(client):
    await client.post("/v1/ops/alerts/webhook", json=am_payload(severity="critical"), headers=H(MON_TOK))
    body = (await client.get("/v1/session/today?strategy_id=ALT-ORB-01&environment=paper",
                             headers=H(PAPER_TOK))).json()
    assert body["alerts"]["firing_total"] == 1
    assert body["alerts"]["firing_by_severity"] == {"critical": 1}
    assert body["alerts"]["monitoring"]["status"] == "never"
    assert body["alerts"]["latest"][0]["alertname"] == "AltAgiFreshnessMissing"


# ── Auth confinement ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("method,path", [
    ("GET", "/v1/ops/alerts"), ("GET", "/v1/intelligence"), ("GET", "/v1/session/today?strategy_id=X"),
    ("POST", "/v1/ops/alerts/worker"), ("POST", "/v1/snapshots"), ("POST", "/v1/intelligence"),
    ("GET", "/v1/risk/status"),
])
async def test_monitoring_principal_confined(client, method, path):
    r = await client.request(method, path, headers=H(MON_TOK), json={})
    assert r.status_code == 403 and r.json()["detail"]["error"] == "ROLE_PRINCIPAL_FORBIDDEN"


async def test_monitoring_can_scrape_metrics(client):
    r = await client.get("/metrics", headers=H(MON_TOK))
    assert r.status_code == 200
    assert "altagi_monitoring_heartbeat_age_seconds" in r.text
    assert "altagi_ops_alerts_firing" in r.text


@pytest.mark.parametrize("tok", [WORKER_TOK, WRITER_TOK, ADMIN_TOK, HERMES_TOK])
async def test_other_principals_cannot_post_webhook(client, tok):
    r = await client.post("/v1/ops/alerts/webhook", json=am_payload(), headers=H(tok))
    assert r.status_code == 403


@pytest.mark.parametrize("tok,code", [(WRITER_TOK, 403), (ADMIN_TOK, 403), (HERMES_TOK, 403),
                                      (READ_TOK, 403), (MON_TOK, 403)])
async def test_only_worker_principal_posts_worker_alerts(client, tok, code):
    r = await client.post("/v1/ops/alerts/worker", json=worker_payload(), headers=H(tok))
    assert r.status_code == code


async def test_unauthenticated_rejected(client):
    assert (await client.post("/v1/ops/alerts/worker", json=worker_payload())).status_code == 401
    assert (await client.post("/v1/ops/alerts/webhook", json=am_payload())).status_code == 401
    assert (await client.get("/v1/ops/alerts")).status_code == 401


def test_startup_checks_monitoring_role(monkeypatch):
    from alt_agi.api.auth import configured_tokens
    assert not [p for p in _experiment_role_problems(configured_tokens()) if "monitoring" in p]
    bad = [dict(t, scopes=["admin"]) if t["name"] == "monitoring" else t for t in TOKENS]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(bad))
    problems = _experiment_role_problems(configured_tokens())
    assert any("monitoring" in p and "exactly the write scope" in p for p in problems)
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(TOKENS))
    monkeypatch.setattr(settings, "MONITORING_PRINCIPALS", "monitoring,hermes")
    assert any("MONITORING_PRINCIPALS" in p for p in _experiment_role_problems(configured_tokens()))
    monkeypatch.setattr(settings, "MONITORING_PRINCIPALS", "monitoring")
    monkeypatch.setattr(settings, "WORKER_ALERT_PRINCIPALS", "orb-worker,hermes")
    assert any("WORKER_ALERT_PRINCIPALS" in p for p in _experiment_role_problems(configured_tokens()))


# ── Purge retention ──────────────────────────────────────────────────────────

async def test_purge_retention(client, db, monkeypatch):
    monkeypatch.setattr(settings, "ALERT_EVENT_RETENTION_DAYS", 30)
    monkeypatch.setattr(settings, "ALERT_RESOLVED_RETENTION_DAYS", 30)
    await client.post("/v1/ops/alerts/webhook", json=am_payload(fp="old"), headers=H(MON_TOK))
    await client.post("/v1/ops/alerts/webhook", json=am_payload(fp="old", status="resolved",
                                                                ends="2026-10-01T00:00:00Z"),
                      headers=H(MON_TOK))
    await client.post("/v1/ops/alerts/webhook", json=am_payload(fp="firing-old"), headers=H(MON_TOK))
    await client.post("/v1/ops/alerts/webhook", json=am_payload(fp="new"), headers=H(MON_TOK))

    def _age():
        db._db.execute("UPDATE ops_alert_events SET received_at = now() - INTERVAL 31 DAY "
                       "WHERE fingerprint IN ('alertmanager:old', 'alertmanager:firing-old')")
        db._db.execute("UPDATE ops_alerts SET last_seen = now() - INTERVAL 31 DAY "
                       "WHERE fingerprint IN ('alertmanager:old', 'alertmanager:firing-old')")
    await db.run_async(_age)

    from alt_agi.ops import purge as purge_mod
    preview = await purge_mod.run_purge(db, dry_run=True)
    assert preview["ops_alerts"]["ops_alert_events_eligible"] == 3
    assert preview["ops_alerts"]["ops_alerts_resolved_eligible"] == 1
    monkeypatch.setattr(purge_mod, "backup_completed_today", lambda now=None: True)
    result = await purge_mod.scheduled_purge(db)
    assert result["ops_alerts"]["total_deleted"] == 4
    left = await db.run_async(lambda: db._db.execute(
        "SELECT fingerprint FROM ops_alerts ORDER BY fingerprint").fetchall())
    assert [r[0] for r in left] == ["alertmanager:firing-old", "alertmanager:new"]   # firing kept
    n = await db.run_async(lambda: db._db.execute("SELECT count(*) FROM ops_alert_events").fetchone()[0])
    assert n == 1


# ── Migration ────────────────────────────────────────────────────────────────

def test_migration_18_upgrades_from_17(tmp_path):
    path = str(tmp_path / "v17.duckdb")
    db = DuckDatabase(path)
    db.connect()
    for t in ("ops_alerts", "ops_alert_events", "ops_monitoring_heartbeat"):
        db._db.execute(f"DROP TABLE {t}")
    db._db.execute("UPDATE metadata SET value='17' WHERE key='schema_version'")
    db.close()

    db2 = DuckDatabase(path)
    db2.connect()
    try:
        assert LATEST_SCHEMA_VERSION == 18 and db2.schema_version == 18
        tables = {r[0] for r in db2._db.execute(
            "SELECT table_name FROM information_schema.tables").fetchall()}
        assert {"ops_alerts", "ops_alert_events", "ops_monitoring_heartbeat"} <= tables
    finally:
        db2.close()
    # Idempotent: re-running the migration on an upgraded file is a no-op.
    from alt_agi.storage.ops_alerts import migration_18_ops_alerts
    db3 = DuckDatabase(path)
    db3.connect()
    try:
        migration_18_ops_alerts(db3._db)
    finally:
        db3.close()
