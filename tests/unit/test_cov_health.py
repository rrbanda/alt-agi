"""Behaviour pinning for alt_agi.api.health (/health and /health/trading-ready).

Repositories and the database are faked so every branch of the readiness verdict
is exercised deterministically (no DuckDB, no clock dependence beyond `now`).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from alt_agi.contracts.errors import EnvironmentForbidden

from alt_agi.api import health as health_mod
from alt_agi.api.auth import Principal
from alt_agi.services import trading_ready as ready_svc


class _FakeDB:
    def __init__(self, ready=True, ready_delay=0.0, schema_delay=0.0, schema=8):
        self._ready, self._rd, self._sd, self._schema = ready, ready_delay, schema_delay, schema

    async def ready(self):
        if self._rd:
            await asyncio.sleep(self._rd)
        return self._ready

    async def current_schema_version(self):
        if self._sd:
            await asyncio.sleep(self._sd)
        return self._schema


def _repos(monkeypatch, *, snaps=(), rankings=(), premarket=()):
    calls = {"snap": [], "intel": []}

    class Snap:
        def __init__(self, db):
            pass

        async def list(self, **kw):
            calls["snap"].append(kw)
            return list(snaps)

    class Intel:
        def __init__(self, db):
            pass

        async def list(self, **kw):
            calls["intel"].append(kw)
            return list(rankings if kw.get("skill_name") == "opportunity-ranking" else premarket)

    monkeypatch.setattr(ready_svc, "SnapshotRepo", Snap)
    monkeypatch.setattr(ready_svc, "IntelligenceRepo", Intel)
    return calls


def _status(monkeypatch, **over):
    st = {"enabled": True, "running": False, "last_run_session": None, "last_error": None, "total_errors": 0}
    st.update(over)
    monkeypatch.setattr(health_mod.pipeline_runner, "get_status", lambda: dict(st))


def _future(hours=4):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


async def _ready(**kw):
    kw.setdefault("strategy_id", "ALT-ORB-01")
    kw.setdefault("environment", "paper")
    kw.setdefault("_auth", None)
    return await health_mod.trading_ready(**kw)


# ── /health ─────────────────────────────────────────────────────────────────

async def test_health_ok(monkeypatch):
    monkeypatch.setattr(health_mod, "get_duck", lambda: _FakeDB(schema=8))
    body = await health_mod.health()
    assert body["status"] == "ok" and body["database"] == "ready" and body["schema_version"] == 8
    assert body["db_engine"] == "duckdb" and body["contract_version"] == health_mod.CONTRACT_SCHEMA_VERSION
    assert body["agent_tier"]["gateway_up"] is None and body["agent_tier"]["gateway_checked_at"] is None


async def test_health_degraded_when_ready_times_out(monkeypatch):
    monkeypatch.setattr(health_mod, "get_duck", lambda: _FakeDB(ready_delay=10))
    real_wait = asyncio.wait_for

    async def fast_wait(coro, timeout):
        return await real_wait(coro, 0.01)

    monkeypatch.setattr(health_mod.asyncio, "wait_for", fast_wait)
    body = await health_mod.health()
    assert body["status"] == "degraded" and body["database"] == "unavailable" and body["schema_version"] is None


async def test_health_degraded_when_schema_version_times_out(monkeypatch):
    monkeypatch.setattr(health_mod, "get_duck", lambda: _FakeDB(schema_delay=10))
    real_wait = asyncio.wait_for

    async def fast_wait(coro, timeout):
        return await real_wait(coro, 0.05)

    monkeypatch.setattr(health_mod.asyncio, "wait_for", fast_wait)
    body = await health_mod.health()
    assert body["status"] == "degraded" and body["schema_version"] is None


async def test_health_reports_cached_gateway(monkeypatch):
    from alt_agi.agent_tier import gateway

    monkeypatch.setattr(health_mod, "get_duck", lambda: _FakeDB())
    monkeypatch.setattr(gateway, "cached", lambda: {"up": True, "checked_at": "2026-12-16T00:00:00+00:00"})
    body = await health_mod.health()
    assert body["agent_tier"]["gateway_up"] is True
    assert body["agent_tier"]["gateway_checked_at"] == "2026-12-16T00:00:00+00:00"


# ── /health/trading-ready ───────────────────────────────────────────────────

async def test_trading_ready_all_green(monkeypatch):
    monkeypatch.setattr(health_mod, "get_duck", lambda: _FakeDB())
    _status(monkeypatch)
    calls = _repos(
        monkeypatch,
        snaps=[{"snapshot_id": "s1", "payload": {"candidates": [{"symbol": "A"}]}, "quality": "COMPLETE",
                "observed_at": "t"}],
        rankings=[{"status": "COMPLETE", "context": {"source_type": "PAPER_ACTUAL"}, "valid_until": _future(),
                   "model_id": "deterministic", "as_of": "a"}],
        premarket=[{"status": "COMPLETE", "typed_output": {"candidates": [1, 2]}, "as_of": "p"}],
    )
    body = await _ready()
    assert body["ready"] is True and body["verdict"] == "READY" and body["blockers"] == []
    assert body["checks"]["candidates_snapshot"] == {"ok": True, "snapshot_id": "s1", "candidate_count": 1,
                                                     "quality": "COMPLETE", "observed_at": "t"}
    cr = body["checks"]["candidate_ranking"]
    assert cr["ok"] and not cr["expired"] and not cr["fixture"] and cr["agent_enriched"] is False
    assert body["checks"]["premarket_scan"] == {"ok": True, "status": "COMPLETE", "candidate_count": 2, "as_of": "p"}
    assert body["checks"]["pipeline_config"]["agent_enabled"] is False
    assert any("not configured" in n for n in body["notes"])
    # scope passed to the repositories
    assert calls["snap"][0]["snapshot_type"] == "CANDIDATES" and calls["snap"][0]["environment"] == "paper"
    assert calls["intel"][0]["exclude_superseded"] is True
    assert set(body) == {"ready", "verdict", "session_date", "strategy_id", "environment", "as_of",
                         "checks", "blockers", "notes"}


async def test_trading_ready_everything_missing_db_down(monkeypatch):
    monkeypatch.setattr(health_mod, "get_duck", lambda: _FakeDB(ready=False))
    _status(monkeypatch, enabled=False)
    _repos(monkeypatch)
    body = await _ready()
    assert body["ready"] is False and body["verdict"] == "DOWN"
    assert body["blockers"][0] == "DATABASE_UNAVAILABLE"
    assert "PIPELINE_DISABLED" in body["blockers"]
    assert any(b.startswith("NO_CANDIDATES_SNAPSHOT_TODAY") for b in body["blockers"])
    assert any(b.startswith("NO_CANDIDATE_RANKING_TODAY") for b in body["blockers"])
    assert body["checks"]["candidates_snapshot"] == {"ok": False}
    assert body["checks"]["candidate_ranking"] == {"ok": False}
    assert body["checks"]["premarket_scan"] == {"ok": False, "status": None, "candidate_count": 0}
    assert any(n.startswith("NO_PREMARKET_SCAN") for n in body["notes"])


async def test_trading_ready_blocked_ranking_problems(monkeypatch):
    monkeypatch.setattr(health_mod, "get_duck", lambda: _FakeDB())
    _status(monkeypatch, last_error="x" * 300)
    _repos(
        monkeypatch,
        snaps=[{"snapshot_id": "s1", "payload": {}}],
        rankings=[{"status": "INSUFFICIENT_DATA", "context": {"source_type": "SYNTHETIC_FIXTURE"},
                   "valid_until": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
                   "model_id": "agent:hermes"}],
        premarket=[{"status": "INSUFFICIENT_DATA", "typed_output": None}],
    )
    body = await _ready(environment="paper")
    assert body["verdict"] == "BLOCKED"
    assert f"PIPELINE_ERROR: {'x' * 120}" in body["blockers"]
    assert "RANKING_NOT_COMPLETE: status=INSUFFICIENT_DATA" in body["blockers"]
    assert any(b.startswith("RANKING_EXPIRED") for b in body["blockers"])
    cr = body["checks"]["candidate_ranking"]
    assert cr["fixture"] is True and cr["agent_enriched"] is True and cr["model_id"] == "agent:hermes"
    assert "CANDIDATES snapshot is present but has zero candidates" in body["notes"]
    assert any("not deterministic" in n for n in body["notes"])
    assert body["checks"]["premarket_scan"]["candidate_count"] == 0
    assert any(n.startswith("PREMARKET_SCAN incomplete") for n in body["notes"])


@pytest.mark.parametrize("valid_until", [None, "not-a-date"])
async def test_trading_ready_unparseable_or_missing_valid_until_counts_as_expired(monkeypatch, valid_until):
    monkeypatch.setattr(health_mod, "get_duck", lambda: _FakeDB())
    _status(monkeypatch)
    _repos(monkeypatch, snaps=[{"payload": {"candidates": [1]}}],
           rankings=[{"status": "COMPLETE", "valid_until": valid_until}],
           premarket=[{"status": "COMPLETE", "typed_output": {"candidates": []}}])
    body = await _ready()
    cr = body["checks"]["candidate_ranking"]
    assert cr["expired"] is True and cr["ok"] is False and cr["model_id"] == "deterministic"
    assert any(b.startswith("RANKING_EXPIRED") for b in body["blockers"])


async def test_trading_ready_environment_forbidden(monkeypatch):
    p = Principal(name="ui", scopes=frozenset({"read"}), environments=frozenset({"paper"}))
    with pytest.raises(EnvironmentForbidden) as exc:
        await _ready(environment="live", _auth=p)
    assert exc.value.status_code == 403
