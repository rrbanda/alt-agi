"""In-process pipeline transport: the thread → event-loop bridge (concurrency, no
deadlock, guards), the runner's async reads, transport selection, and drift between the
in-process query models and the routers' Query(...) parameters (OpenAPI)."""
from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from alt_agi.main import app
from alt_agi.pipeline import inprocess
from alt_agi.pipeline.inprocess import CalledOnEventLoop, InProcessTimeout, InProcessTransport, NoEventLoop
from alt_agi.pipeline.transport import HttpTransport, ShadowTransport, build_transport, run_recorder
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck
from tests.golden import harness as h


async def _noop_monitor(*a, **k):
    return None


@pytest.fixture
def env(monkeypatch):
    h.apply_settings(monkeypatch)
    db = DuckDatabase(":memory:")
    db.connect()
    set_duck(db)
    with patch("alt_agi.main.freshness_mod.run_monitor", new=_noop_monitor):
        yield db
    db.close()


@pytest.fixture
def app_loop():
    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    t.join(5)
    loop.close()


def _record(i: int) -> dict:
    ctx = {**h.public_ctx(), "strategy_id": "__market__"}
    at = h.et(8, 0).isoformat()
    return {"intelligence_id": f"premarket-scan-{h.SESSION}-c{i}", "skill_name": "premarket-scan",
            "skill_version": "1.0.0", "model_id": "deterministic", "context": ctx, "as_of": at,
            "valid_until": h.et(16, 0).isoformat(), "status": "COMPLETE", "summary": f"scan {i}",
            "evidence": [], "findings": [], "metrics": {}, "limitations": [],
            "typed_output_type": "PremktScanResult",
            "typed_output": {"session_date": h.SESSION, "candidates": [], "total_scanned": 0,
                             "scan_time": at, "limitations": []}}


def test_concurrent_threads_share_the_loop_and_single_writer_without_deadlock(env, app_loop):
    """32 worker threads publish + read through one loop and the single DuckDB writer,
    while the loop keeps serving its own coroutines (it is never blocked)."""
    t = InProcessTransport(h.PIPE_TOK, loop=app_loop, timeout=20.0)

    def work(i: int):
        out = t.post("/v1/intelligence", _record(i))
        got = t.get(f"/v1/intelligence/{out['intelligence_id']}")
        listed = t.get("/v1/intelligence", {"typed_output_type": "PremktScanResult", "limit": "200",
                                             "exclude_expired": "false"})
        return out["created"], got["intelligence_id"], len(listed["items"])

    ticks: list[float] = []

    async def heartbeat():
        for _ in range(20):
            ticks.append(time.monotonic())
            await asyncio.sleep(0.01)

    hb = asyncio.run_coroutine_threadsafe(heartbeat(), app_loop)
    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(work, range(32)))
    hb.result(timeout=10)
    assert all(created for created, _id, _n in results)
    assert sorted(i for _c, i, _n in results) == sorted(f"premarket-scan-{h.SESSION}-c{i}" for i in range(32))
    assert len(ticks) == 20
    # replays are idempotent from any thread
    assert t.post("/v1/intelligence", _record(0))["created"] is False


def test_sync_call_on_the_loop_thread_raises_instead_of_deadlocking(env, app_loop):
    t = InProcessTransport(h.PIPE_TOK, loop=app_loop, timeout=5.0)

    async def on_loop():
        with pytest.raises(CalledOnEventLoop):
            t.get("/v1/intelligence")
        return (await t.arequest("GET", "/v1/intelligence")).status_code   # async callers use arequest

    assert asyncio.run_coroutine_threadsafe(on_loop(), app_loop).result(timeout=5) == 200


@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_refused_and_timed_out_calls_leave_no_unawaited_coroutine(env):
    """A call that never reaches the loop (stopped, then closed loop) must not create the
    coroutine at all — no 'coroutine ... was never awaited' (a silently dropped request)."""
    import gc
    import warnings

    idle = asyncio.new_event_loop()
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        with pytest.raises(InProcessTimeout):
            InProcessTransport(h.PIPE_TOK, loop=idle, timeout=0.1).get("/v1/intelligence")
        idle.close()          # drops the pending callback: nothing was created to leak
        closed = asyncio.new_event_loop()
        closed.close()
        with pytest.raises(RuntimeError):
            InProcessTransport(h.PIPE_TOK, loop=closed).get("/v1/intelligence")
        gc.collect()


def test_no_loop_and_timeout(env):
    with pytest.raises(NoEventLoop):
        InProcessTransport(h.PIPE_TOK, loop=None).get("/v1/intelligence")
    idle = asyncio.new_event_loop()   # never runs: the call cannot complete
    try:
        with pytest.raises(InProcessTimeout) as ei:
            InProcessTransport(h.PIPE_TOK, loop=idle, timeout=0.2).get("/v1/intelligence")
        assert isinstance(ei.value, httpx.TimeoutException)   # same class of error as the HTTP path
    finally:
        idle.close()


def test_runner_skills_in_pool_threads_inprocess(env, app_loop, monkeypatch):
    """The real chain shape: regime + catalyst research concurrently on pipeline threads
    (catalyst research fans out its own SEC reads), then the ranking."""
    from tests.integration.test_pipeline_transport_dual_run import _fake_market
    from alt_agi.pipeline.deterministic import DeterministicSkillRunner

    h.install_sql_clock(env)
    _fake_market(monkeypatch)
    client = TestClient(app)
    with h.frozen(h.et(9, 35, 5)):
        assert client.post("/v1/snapshots", json=h.candidates_snapshot(), headers=h.H(h.WORKER_TOK)).status_code == 201
    snap = client.get(f"/v1/snapshots/candidates-{h.SESSION}-golden", headers=h.H(h.PIPE_TOK)).json()
    ctx = {**h.worker_ctx(), "installation_id": "pipeline-runner-01"}

    def mk(c):
        return DeterministicSkillRunner(base_url="http://x", token=h.PIPE_TOK, strategy_context=c,
                                        session_date=h.SESSION, timeout=10.0, extractor=None,
                                        transport=InProcessTransport(h.PIPE_TOK, loop=app_loop, timeout=10.0))

    pub, paper = mk({**ctx, "source_type": "PUBLIC_OBSERVATION"}), mk(ctx)
    with h.providers_patched(), h.frozen(h.et(9, 36)), ThreadPoolExecutor(max_workers=4) as pool:
        regime_f = pool.submit(pub.run_market_regime)
        cat_f = pool.submit(pub.run_catalyst_research, ["NVDA", "JBL", "MEGL"])
        regime, catalyst = regime_f.result(timeout=30), cat_f.result(timeout=30)
        ranking = pool.submit(paper.run_opportunity_ranking, snap, regime, catalyst, upstream_errors={}).result(30)
    assert regime["status"] == "COMPLETE" and catalyst["status"] == "COMPLETE"
    assert ranking["created"] is True and ranking["intelligence_id"].startswith(f"opportunity-ranking-{h.SESSION}-")


# ── runner.py async reads (on the loop) ──────────────────────────────────────

async def test_runner_reads_inprocess(env, monkeypatch):
    from alt_agi.config import settings
    from alt_agi.pipeline import runner

    monkeypatch.setattr(settings, "PIPELINE_TRANSPORT", "inprocess")
    monkeypatch.setattr(settings, "PIPELINE_ENVIRONMENTS", "paper")

    def boom(*a, **k):
        raise AssertionError("no HTTP in inprocess mode")

    monkeypatch.setattr(runner.httpx, "AsyncClient", boom)
    snap = h.candidates_snapshot()
    snap["context"] = {**snap["context"]}
    from alt_agi.services import snapshots as snap_svc
    from alt_agi.services.principals import authenticate
    await snap_svc.create_snapshot(snap, authenticate(h.PIPE_TOK))
    headers = h.H(h.PIPE_TOK)
    listed = await runner._list_candidate_snapshots("http://unused", headers, h.SESSION)
    assert [s["snapshot_id"] for s in listed] == [snap["snapshot_id"]]
    assert await runner._ranking_exists(listed[0], "http://unused", headers, h.SESSION) is False
    # a principal outside its environments is refused exactly like over HTTP
    monkeypatch.setattr(settings, "PIPELINE_ENVIRONMENTS", "paper,live")
    with pytest.raises(RuntimeError, match="HTTP 403"):
        await runner._list_candidate_snapshots("http://unused", h.H(h.WORKER_TOK), h.SESSION)


async def test_runner_reads_shadow_compares(env, monkeypatch):
    from alt_agi import observability as obs
    from alt_agi.config import settings
    from alt_agi.pipeline import runner

    monkeypatch.setattr(settings, "PIPELINE_TRANSPORT", "both")
    real = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient",
                        lambda *a, **k: real(transport=httpx.ASGITransport(app=app), **k))
    sample = obs.PIPELINE_TRANSPORT_MISMATCHES.labels(method="GET", route="/v1/snapshots")
    before = sample._value.get()
    assert await runner._list_candidate_snapshots("http://test", h.H(h.PIPE_TOK), h.SESSION) == []
    assert sample._value.get() == before


# ── selection ────────────────────────────────────────────────────────────────

def test_build_transport_modes(monkeypatch, app_loop):
    from alt_agi.config import settings
    from alt_agi.extractors.recorder import HttpRunRecorder, TransportRunRecorder

    assert isinstance(build_transport("http://a", "t"), HttpTransport)          # default: http
    assert settings.PIPELINE_TRANSPORT == "http"
    assert isinstance(build_transport("http://a", "t", mode="inprocess", loop=app_loop), InProcessTransport)
    assert isinstance(build_transport("http://a", "t", mode="both", loop=app_loop), ShadowTransport)
    assert isinstance(run_recorder("http://a", "t"), HttpRunRecorder)
    monkeypatch.setattr(settings, "PIPELINE_TRANSPORT", "inprocess")
    assert isinstance(run_recorder("http://a", "t"), TransportRunRecorder)
    monkeypatch.setattr(settings, "PIPELINE_TRANSPORT", "bogus")
    with pytest.raises(ValueError, match="PIPELINE_TRANSPORT"):
        build_transport("http://a", "t")


def test_extractor_run_recorder_inprocess(env, app_loop):
    from alt_agi.extractors.recorder import TransportRunRecorder

    rec = TransportRunRecorder(InProcessTransport(h.PIPE_TOK, loop=app_loop))
    row = {"run_id": "run-0001", "task": "catalyst_classification", "task_version": "1", "prompt_sha256": "a" * 64,
           "model": "m", "provider": "openai", "params": {}, "input_digest": "b" * 64, "input": {},
           "raw_response": "{}", "parsed": {"x": 1}, "valid": True, "error": None, "latency_ms": 5,
           "intelligence_id": None}
    assert rec.record(row) is True
    assert rec.record({**row, "parsed": {"x": 2}}) is False        # 409 conflict
    assert rec.record({**row, "run_id": "x"}) is False             # 422 (run_id too short)
    hermes = TransportRunRecorder(InProcessTransport(h.HERMES_TOK, loop=app_loop))
    assert hermes.record({**row, "run_id": "run-0002"}) is False   # agents may not record runs


# ── drift: in-process query models == the routers' Query(...) parameters ─────

@pytest.mark.parametrize("route", [r for r in inprocess.ROUTES.values() if r.params is not None],
                         ids=lambda r: r.template)
def test_query_models_match_openapi(route):
    op = app.openapi()["paths"][route.template][route.method.lower()]
    api = {p["name"]: p for p in op.get("parameters", []) if p["in"] == "query"}
    fields = route.params.model_fields
    assert set(api) == set(fields)
    for name, p in api.items():
        f, schema = fields[name], p["schema"]
        assert p.get("required", False) == f.is_required(), name
        if not f.is_required():
            assert schema.get("default") == f.default, name
        bounds = {k: v for m in f.metadata for k, v in (("minimum", getattr(m, "ge", None)),
                                                         ("maximum", getattr(m, "le", None))) if v is not None}
        assert {k: schema[k] for k in ("minimum", "maximum") if k in schema} == bounds, name


def test_route_scopes_match_the_central_policy():
    from alt_agi.api.auth import required_scope

    for route in [*inprocess.ROUTES.values(), inprocess._BY_ID_ROUTE]:
        path = route.template.replace("{intelligence_id}", "x")
        assert required_scope(route.method, path) == route.scope, route.template
