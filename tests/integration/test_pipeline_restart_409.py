"""Regression: after an evening restart the snapshot chain re-ran the morning's CANDIDATES
snapshot on every poll and 409'd on its opportunity-ranking id.

Root cause: "already ranked" was checked with exclude_expired=true, and the ranking
expires at 16:30 ET — so after the close the stored ranking was invisible, the chain
re-ran with after-hours prices, and the content-addressed ranking id conflicted.

These tests use the real API (in-memory DuckDB):
1. the poll treats a snapshot as processed when an EXPIRED ranking cites it;
2. the ranking skill finds the expired ranking itself (environment-scoped list);
3. a 409 on the ranking id for the same snapshot is "already done", not an error;
4. the automatic chain does not run after the session close;
5. failure counters reset at the ET session boundary.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from unittest.mock import patch

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")

from alt_agi import observability  # noqa: E402
from alt_agi.main import app  # noqa: E402
from alt_agi.market_calendar import ET  # noqa: E402
from alt_agi.pipeline import deterministic as det  # noqa: E402
from alt_agi.pipeline import runner as runner_mod  # noqa: E402
from alt_agi.pipeline.deterministic import DeterministicSkillRunner  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402

SESSION = "2026-12-16"           # a past session: its 16:30 ET ranking expiry has passed
STRAT = "ALT-ORB-01"
SNAP_ID = "snap-cand-restart"
DIGEST = "abcdef0123456789ffff"
MORNING = datetime(2026, 12, 16, 14, 36, tzinfo=timezone.utc)   # 09:36 ET
EVENING = datetime(2026, 12, 16, 23, 5, tzinfo=timezone.utc)    # 18:05 ET (redeploy)

CTX = {"installation_id": "pipeline-runner-01", "environment": "paper", "account_ref": "acct",
       "strategy_id": STRAT, "strategy_version": "1.0.0", "config_digest": "cd",
       "data_feed": "iex", "source_type": "PAPER_ACTUAL", "session_date": SESSION}

SNAPSHOT = {
    "snapshot_id": SNAP_ID, "snapshot_type": "CANDIDATES", "context": CTX, "source_ref": "it",
    "observed_at": "2026-12-16T14:35:00Z", "available_at": "2026-12-16T14:35:00Z",
    "quality": "COMPLETE", "content_digest": DIGEST,
    "payload": {"candidates": [
        {"symbol": "NVDA", "baseline_rank": 1, "relative_volume": "3", "atr": "4",
         "or_open": "100", "or_low": "99", "static_eligible": True},
        {"symbol": "AMD", "baseline_rank": 2, "relative_volume": "2", "atr": "3",
         "or_open": "50", "or_low": "49", "static_eligible": True},
    ]},
}


@pytest_asyncio.fixture
async def client():
    db = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    db.close()


def _paper_runner(loop_client: AsyncClient, loop: asyncio.AbstractEventLoop, *, skip_precheck=False
                  ) -> tuple[DeterministicSkillRunner, list[dict]]:
    """A ranking runner whose /v1/intelligence calls hit the real app (from a worker thread)."""
    r = DeterministicSkillRunner(base_url="http://test", token="t", strategy_context=dict(CTX),
                                 session_date=SESSION, timeout=5.0)
    posted: list[dict] = []

    def _call(coro):
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=10)

    def _get(path, params=None):
        if skip_precheck and path == "/v1/intelligence":
            return {"items": []}          # simulate the old check that missed expired rankings
        resp = _call(loop_client.get(path, params=params))
        resp.raise_for_status()
        return resp.json()

    def _post(path, body):
        if path == "/v1/analytics/ranking":
            return {"rankings": [
                {"symbol": "NVDA", "baseline_rank": 1, "contextual_rank": 1, "feature_contributions": {}},
                {"symbol": "AMD", "baseline_rank": 2, "contextual_rank": 2, "feature_contributions": {}},
            ]}
        posted.append(body)
        resp = _call(loop_client.post(path, json=body))
        resp.raise_for_status()
        return resp.json()

    r._get = _get
    r._post = _post
    return r, posted


async def _rank(client, *, now, gap_pct=0.0, skip_precheck=False):
    loop = asyncio.get_running_loop()
    r, posted = _paper_runner(client, loop, skip_precheck=skip_precheck)
    with patch.object(det, "_now_utc", return_value=now), \
         patch("alt_agi.adapters.yahoo_finance._fetch_spy_premarket_gap_sync",
               return_value={"available": gap_pct != 0, "direction": "up" if gap_pct else "flat",
                             "gap_pct": gap_pct}), \
         patch("alt_agi.adapters.yahoo_finance.fetch_ah_data_batch_sync", return_value={}):
        snap = (await client.get(f"/v1/snapshots/{SNAP_ID}")).json()
        result = await loop.run_in_executor(None, r.run_opportunity_ranking, snap, None, None)
    return result, posted


async def _seed_morning_ranking(client) -> str:
    resp = await client.post("/v1/snapshots", json=SNAPSHOT)
    assert resp.status_code in (200, 201), resp.text
    result, posted = await _rank(client, now=MORNING)
    assert result.get("created") is True, result
    return posted[0]["intelligence_id"]


def _patch_async_client(monkeypatch):
    real = httpx.AsyncClient
    monkeypatch.setattr(runner_mod.httpx, "AsyncClient",
                        lambda *a, **k: real(transport=ASGITransport(app=app),
                                             **{**k, "base_url": "http://test"}))


async def test_poll_treats_snapshot_with_expired_ranking_as_processed(client, monkeypatch):
    rid = await _seed_morning_ranking(client)
    # the ranking is expired now (valid until 16:30 ET on SESSION) — the old check missed it
    old_check = (await client.get("/v1/intelligence", params={
        "typed_output_type": "CandidateRanking", "strategy_id": STRAT, "environment": "paper",
        "session_date": SESSION, "exclude_expired": "true"})).json()["items"]
    assert old_check == []

    _patch_async_client(monkeypatch)
    snap = (await client.get(f"/v1/snapshots/{SNAP_ID}")).json()
    assert await runner_mod._ranking_exists(snap, "http://test", {}, SESSION) is True

    # a fresh process (empty in-memory state) polling in-window does not re-run the chain
    ran: list[str] = []

    async def _noop(*a, **k):
        return None

    async def _chain(s, *a, **k):
        ran.append(s["snapshot_id"])

    async def _list(base, headers, day):
        return [snap]

    monkeypatch.setattr(runner_mod, "session_date_et", lambda: SESSION)
    monkeypatch.setattr(runner_mod, "is_trading_day", lambda d: True)
    monkeypatch.setattr(runner_mod, "_chain_window_open", lambda d: True)
    for fn in ("_auto_import_if_needed", "_run_premarket_scan_if_needed", "_run_premarket_regime_if_needed",
               "_run_event_calendar_if_needed", "_run_eligibility_if_needed"):
        monkeypatch.setattr(runner_mod, fn, _noop)
    monkeypatch.setattr(runner_mod, "_list_candidate_snapshots", _list)
    monkeypatch.setattr(runner_mod, "_run_pipeline_for_snapshot", _chain)
    await runner_mod._poll_and_run()
    assert ran == [], f"chain re-ran an already-ranked snapshot (ranking {rid})"


async def test_ranking_skill_finds_expired_ranking_and_does_not_republish(client):
    rid = await _seed_morning_ranking(client)
    result, posted = await _rank(client, now=EVENING, gap_pct=1.7)
    assert result["created"] is False
    assert result["existing"]["intelligence_id"] == rid
    assert posted == []


async def test_ranking_409_for_same_snapshot_is_already_done(client):
    rid = await _seed_morning_ranking(client)
    # evening re-run with different (after-hours) inputs; pre-check bypassed → POST 409s
    result, posted = await _rank(client, now=EVENING, gap_pct=1.7, skip_precheck=True)
    assert [p["intelligence_id"] for p in posted] == [rid]       # same content-addressed id
    assert result["created"] is False
    assert result["existing"]["intelligence_id"] == rid
    history = (await client.get("/v1/intelligence/history", params={
        "typed_output_type": "CandidateRanking", "strategy_id": STRAT, "environment": "paper",
        "limit": "50"})).json()["items"]
    assert [h["intelligence_id"] for h in history] == [rid]      # never re-published / superseded


def test_chain_window_closes_at_session_close():
    assert runner_mod._chain_window_open(SESSION, datetime(2026, 12, 16, 9, 36, tzinfo=ET)) is True
    assert runner_mod._chain_window_open(SESSION, datetime(2026, 12, 16, 15, 59, tzinfo=ET)) is True
    assert runner_mod._chain_window_open(SESSION, datetime(2026, 12, 16, 16, 0, tzinfo=ET)) is False
    assert runner_mod._chain_window_open(SESSION, datetime(2026, 12, 16, 18, 5, tzinfo=ET)) is False
    assert runner_mod._chain_window_open("2026-12-19", datetime(2026, 12, 19, 10, 0, tzinfo=ET)) is False  # Sat


@pytest.mark.parametrize("manual,expected", [(False, 0), (True, 1)])
async def test_after_close_poll_skips_chain_unless_manual(monkeypatch, manual, expected):
    calls: list[str] = []

    async def _noop(*a, **k):
        return None

    async def _list(base, headers, day):
        calls.append(day)
        return []

    monkeypatch.setattr(runner_mod, "is_trading_day", lambda d: True)
    monkeypatch.setattr(runner_mod, "_chain_window_open", lambda d: False)
    for fn in ("_auto_import_if_needed", "_run_premarket_scan_if_needed", "_run_premarket_regime_if_needed",
               "_run_event_calendar_if_needed", "_run_eligibility_if_needed"):
        monkeypatch.setattr(runner_mod, fn, _noop)
    monkeypatch.setattr(runner_mod, "_list_candidate_snapshots", _list)
    await runner_mod._poll_and_run(manual=manual)
    assert len(calls) == expected


def test_failure_counters_reset_at_session_boundary(monkeypatch):
    from prometheus_client import REGISTRY

    monkeypatch.setattr(runner_mod.state(), "counters_session", "2026-12-16")
    for _ in range(6):
        observability.mark_job_failure("snapshot_chain")
    runner_mod.state().poll_failures["ranking-check"] = 9
    runner_mod._roll_session("2026-12-16")          # same session: untouched
    assert REGISTRY.get_sample_value("altagi_pipeline_job_consecutive_failures",
                                     {"task": "snapshot_chain"}) == 6
    runner_mod._roll_session("2026-12-17")          # next session: fresh start
    assert REGISTRY.get_sample_value("altagi_pipeline_job_consecutive_failures",
                                     {"task": "snapshot_chain"}) == 0
    assert runner_mod.state().poll_failures == {}
    assert observability.job_health().failures["snapshot_chain"] == 0
