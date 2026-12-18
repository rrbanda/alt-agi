"""Dual-run: every pipeline skill for the golden session, once over HTTP and once
in-process, into two fresh databases — the stored state must be byte-identical (ids,
payloads, content digests, supersession, recorded_at, snapshots) and so must the error
behaviour (409 re-run, 403 non-deterministic writer, 401, provider outage, 500).

Both runs go through the real routes / services (only the upstream providers are faked,
underneath ``services.market_data``), with production auth and the golden clock.
"""
from __future__ import annotations

import asyncio
import json
import threading
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from alt_agi.main import app
from alt_agi.pipeline.deterministic import DeterministicSkillRunner
from alt_agi.pipeline.inprocess import InProcessTransport
from alt_agi.pipeline.transport import HttpTransport, ShadowTransport
from alt_agi.services import market_data as md_svc
from alt_agi.services import ratelimit
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck
from tests.golden import harness as h

BASE = "http://testserver"


async def _noop_monitor(*a, **k):
    return None


@pytest.fixture
def app_loop():
    """A running event loop on its own thread — the role the app's loop plays in production."""
    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    t.join(5)
    loop.close()


@pytest.fixture
def golden_env(monkeypatch):
    h.apply_settings(monkeypatch)
    with patch("alt_agi.main.freshness_mod.run_monitor", new=_noop_monitor):
        yield


@contextmanager
def fresh_db():
    db = DuckDatabase(":memory:")
    db.connect()
    h.install_sql_clock(db)
    set_duck(db)
    ratelimit.reset()
    try:
        yield db
    finally:
        db.close()


# ── providers faked underneath the market-data service (both transports share them) ──

def _fake_market(monkeypatch, *, regime_raises: Exception | None = None, regime_down: bool = False) -> None:
    fake = h.FakeMarketData()

    async def regime(days, before):
        if regime_raises is not None:
            raise regime_raises
        if regime_down:
            return {"spy_available": False, "spy_returns": [], "qqq_returns": [],
                    "limitations": ["SPY data unavailable"]}
        return fake("/v1/market-data/regime-inputs")

    async def daily(symbols, days, before):
        return fake("/v1/market-data/daily")

    async def intraday(symbol, interval, days):
        return fake("/v1/market-data/intraday")

    async def lookup_cik(symbol):
        return f"cik-{symbol}", None

    async def fetch_filings(cik, forms, max_results):
        return h.FakeMarketData.FILINGS.get(cik.removeprefix("cik-"), []), None

    monkeypatch.setattr(md_svc.yahoo, "spy_regime_inputs", lambda days, before: regime(days, before))
    monkeypatch.setattr(md_svc.yahoo, "daily_bars", lambda symbols, days, before: daily(symbols, days, before))
    monkeypatch.setattr(md_svc.yahoo, "intraday_bars", lambda symbol, interval, days: intraday(symbol, interval, days))
    monkeypatch.setattr(md_svc.edgar, "lookup_cik", lookup_cik)
    monkeypatch.setattr(md_svc.edgar, "fetch_filings", fetch_filings)


# ── transports ──────────────────────────────────────────────────────────────

def _http(client, token=h.PIPE_TOK):
    return HttpTransport(BASE, token, 5.0, client=client)


def _inproc(loop, token=h.PIPE_TOK):
    return InProcessTransport(token, loop=loop, timeout=10.0)


def _factory(transport_for):
    def make(client, ctx, market):
        return DeterministicSkillRunner(base_url=BASE, token=h.PIPE_TOK, strategy_context=ctx,
                                        session_date=h.SESSION, timeout=5.0, extractor=None,
                                        transport=transport_for(client))
    return make


def _state(client, db, out) -> dict[str, Any]:
    ids = [r[0] for r in db._db.execute(
        "SELECT intelligence_id FROM intelligence ORDER BY recorded_at, intelligence_id").fetchall()]
    rows = db._db.execute("SELECT * FROM intelligence ORDER BY intelligence_id").fetchall()
    snaps = db._db.execute("SELECT * FROM snapshots ORDER BY snapshot_id").fetchall()
    return {
        "ids": ids,
        "rows": json.loads(json.dumps(rows, default=str)),
        "records": {i: h.stored_record(client, db, i) for i in ids},
        "snapshots": json.loads(json.dumps(snaps, default=str)),
        "outputs": json.loads(json.dumps(out, default=str, sort_keys=True)),
    }


def _run(monkeypatch, transport_for, **market) -> dict[str, Any]:
    _fake_market(monkeypatch, **market)
    with fresh_db() as db:
        client = TestClient(app)
        out = h.run_session(client, db, make=_factory(transport_for))
        return _state(client, db, out)


def test_session_records_identical_over_http_and_inprocess(golden_env, monkeypatch, app_loop):
    from alt_agi.pipeline import inprocess

    over_http = _run(monkeypatch, _http)
    calls: list[tuple[str, str]] = []
    real = inprocess.InProcessTransport.arequest

    async def spy(self, method, path, params=None, body=None):
        calls.append((method, inprocess.route_template(method, path)))
        return await real(self, method, path, params, body)

    monkeypatch.setattr(inprocess.InProcessTransport, "arequest", spy)
    in_process = _run(monkeypatch, lambda client: _inproc(app_loop))
    # every in-process route the skills use was exercised
    assert {t for _m, t in calls} >= {
        "/v1/intelligence", "/v1/intelligence/{intelligence_id}", "/v1/market-data/regime-inputs",
        "/v1/market-data/daily", "/v1/market-data/intraday", "/v1/market-data/sec-filings",
        "/v1/analytics/market", "/v1/analytics/ranking"}
    assert len(over_http["ids"]) >= 8      # every skill published (regime x2, scans, calendar x2, ...)
    assert over_http["ids"] == in_process["ids"]
    assert over_http["rows"] == in_process["rows"]           # incl. content_digest, supersedes_id, recorded_at
    assert over_http["records"] == in_process["records"]
    assert over_http["snapshots"] == in_process["snapshots"]
    assert over_http["outputs"] == in_process["outputs"]


def test_shadow_mode_matches_and_publishes_once(golden_env, monkeypatch, app_loop, caplog):
    from alt_agi import observability as obs

    def mismatches() -> float:
        return sum(s.value for m in obs.PIPELINE_TRANSPORT_MISMATCHES.collect() for s in m.samples
                   if s.name.endswith("_total"))

    before = mismatches()
    over_http = _run(monkeypatch, _http)
    shadow = _run(monkeypatch, lambda client: ShadowTransport(_http(client), _inproc(app_loop)))
    assert shadow["rows"] == over_http["rows"] and shadow["ids"] == over_http["ids"]   # nothing written twice
    assert mismatches() == before, [r.message for r in caplog.records if "mismatch" in r.message]


def test_shadow_mode_reports_a_difference_and_keeps_http_authoritative(golden_env, monkeypatch, app_loop, caplog):
    from alt_agi import observability as obs
    from alt_agi.pipeline import inprocess

    real = inprocess.InProcessTransport.arequest

    async def skewed(self, method, path, params=None, body=None):
        reply = await real(self, method, path, params, body)
        if path == "/v1/market-data/regime-inputs":
            return inprocess.Reply(reply.status_code, {**reply.body, "vix_latest_close": "99.0"})
        return reply

    _fake_market(monkeypatch)
    monkeypatch.setattr(inprocess.InProcessTransport, "arequest", skewed)
    sample = obs.PIPELINE_TRANSPORT_MISMATCHES.labels(method="GET", route="/v1/market-data/regime-inputs")
    before = sample._value.get()
    with fresh_db() as db:
        client = TestClient(app)
        t = ShadowTransport(_http(client), _inproc(app_loop))
        got = t.get("/v1/market-data/regime-inputs", {"days": "10", "before": h.SESSION})
    assert got["vix_latest_close"] == "14.80"                     # the HTTP answer
    assert sample._value.get() == before + 1
    assert any("transport mismatch GET /v1/market-data/regime-inputs" in r.message for r in caplog.records)


# ── error behaviour ─────────────────────────────────────────────────────────

def _error(fn) -> tuple[int, Any, str]:
    with pytest.raises(httpx.HTTPStatusError) as ei:
        fn()
    resp = ei.value.response
    try:
        body: Any = resp.json()
    except ValueError:
        body = resp.text
    return resp.status_code, body, str(ei.value).split(" for url ")[0]


def _both(monkeypatch, app_loop, scenario, **market):
    """Run ``scenario(make, client)`` against a fresh DB for each transport, where
    ``make(token)`` builds that transport for a token."""
    _fake_market(monkeypatch, **market)
    results = []
    for kind in ("http", "inprocess"):
        with fresh_db():
            client = TestClient(app, raise_server_exceptions=False)

            def make(token=h.PIPE_TOK, kind=kind, client=client):
                return _http(client, token) if kind == "http" else _inproc(app_loop, token)

            results.append(scenario(make, client))
    return results


def _runner(transport, token=h.PIPE_TOK):
    return DeterministicSkillRunner(base_url=BASE, token=token, strategy_context=h.public_ctx(),
                                    session_date=h.SESSION, timeout=5.0, extractor=None, transport=transport)


def test_fixed_id_rerun_409_identical(golden_env, monkeypatch, app_loop):
    def scenario(make, client):
        with h.providers_patched():
            r = _runner(make())
            with h.frozen(h.et(9, 36)):
                first = r.run_market_regime()
            record = client.get(f"/v1/intelligence/{first['intelligence_id']}", headers=h.H(h.READ_TOK)).json()
            # the raw 409: same id, different content
            body = {k: record[k] for k in ("intelligence_id", "skill_name", "skill_version", "model_id",
                                           "context", "as_of", "valid_until", "status", "summary",
                                           "evidence", "findings", "metrics", "limitations",
                                           "typed_output_type", "typed_output")}
            body["summary"] = "changed"
            with h.frozen(h.et(9, 37)):
                conflict = _error(lambda: r._post("/v1/intelligence", body))
            # after expiry the fixed id 409s and the record is re-published as <id>-r<ts>
            with h.frozen(h.et(14, 0)):
                rerun = r.run_market_regime()
        return conflict, rerun["intelligence_id"], rerun.get("supersedes_id"), rerun.get("created")

    over_http, in_process = _both(monkeypatch, app_loop, scenario)
    assert over_http == in_process
    assert over_http[0][0] == 409 and "already exists with different content" in over_http[0][1]["detail"]
    assert over_http[1].startswith(f"market-regime-{h.SESSION}-open-r")
    assert over_http[2] == f"market-regime-{h.SESSION}-open"


def test_non_deterministic_and_unauthorised_writers_identical(golden_env, monkeypatch, app_loop):
    def scenario(make, client):
        out = {}
        for name, tok in (("admin-not-producer", h.ADMIN_TOK), ("read-only", h.READ_TOK),
                          ("unknown-token", "not-a-token-0123456789")):
            with h.providers_patched(), h.frozen(h.et(8, 5)):
                out[name] = _error(_runner(make(tok), tok).run_market_regime)
        return out

    over_http, in_process = _both(monkeypatch, app_loop, scenario)
    assert over_http == in_process
    assert over_http["admin-not-producer"][0] == 403
    assert over_http["read-only"][0] == 403 and over_http["read-only"][1]["detail"]["error"] == "INSUFFICIENT_SCOPE"
    assert over_http["unknown-token"][0] == 401


@pytest.mark.parametrize("outage", [{"regime_down": True}, {"regime_raises": RuntimeError("yahoo down")}])
def test_provider_outage_identical(golden_env, monkeypatch, app_loop, outage):
    def scenario(make, client):
        with h.providers_patched(), h.frozen(h.et(8, 5)):
            r = _runner(make())
            try:
                res = r.run_market_regime()
            except httpx.HTTPStatusError as exc:
                return "error", exc.response.status_code, exc.response.text
            rec = client.get(f"/v1/intelligence/{res['intelligence_id']}", headers=h.H(h.READ_TOK)).json()
            return "published", rec["status"], rec["limitations"], rec["metrics"]

    over_http, in_process = _both(monkeypatch, app_loop, scenario, **outage)
    assert over_http == in_process
    if "regime_down" in outage:
        assert over_http[0] == "published" and over_http[1] == "INSUFFICIENT_DATA"
    else:
        assert over_http[:2] == ("error", 500)


def test_validation_error_and_unknown_route(golden_env, monkeypatch, app_loop):
    from alt_agi.pipeline.inprocess import UnsupportedRoute

    _fake_market(monkeypatch)
    with fresh_db():
        client = TestClient(app)
        bad = {"days": "1"}  # below the route's ge=5
        a = _error(lambda: _http(client).get("/v1/market-data/regime-inputs", bad))
        b = _error(lambda: _inproc(app_loop).get("/v1/market-data/regime-inputs", bad))
        assert a[0] == b[0] == 422
        assert [e["loc"] for e in a[1]["detail"]] == [e["loc"] for e in b[1]["detail"]] == [["query", "days"]]
        with pytest.raises(UnsupportedRoute):
            _inproc(app_loop).get("/v1/risk/status")
