"""Behaviour pinning for alt_agi.pipeline.runner background jobs.

Clock is frozen by patching ``runner.datetime``; DeterministicSkillRunner, the backend
adapter and the snapshot repository are faked. Module globals are reset between tests
by the autouse fixture in tests/conftest.py.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import httpx
import pytest

import alt_agi.pipeline.runner as runner_mod

ET = ZoneInfo("America/New_York")
SESSION = "2026-12-16"   # Wednesday, regular session


def _at(h, m):
    return datetime(2026, 12, 16, h, m, tzinfo=ET)


def _clock(dt):
    p = patch("alt_agi.pipeline.runner.datetime")
    mock = p.start()
    mock.now.return_value = dt
    return p


# ── _auto_import_if_needed ─────────────────────────────────────────────────

class _Repo:
    def __init__(self, outcomes):
        self.outcomes, self.rows = outcomes, []

    async def insert(self, row):
        self.rows.append(row)
        out = self.outcomes.get(row["snapshot_id"], "created")
        if isinstance(out, Exception):
            raise out
        return out


@pytest.fixture
def auto_import(monkeypatch):
    from alt_agi.services import backend_import, provenance
    from alt_agi.storage.duckdb_repositories import ConflictError

    state = {"snaps": [], "checkpoints": 0, "raise": None}
    repo = _Repo({"conf": ConflictError("x"), "err": RuntimeError("disk"), "dup": "exists"})

    class Adapter:
        async def import_snapshots(self, *, snapshot_type=None, session_date=None):
            state["args"] = (snapshot_type, session_date)
            if state["raise"]:
                raise state["raise"]
            return state["snaps"]

    class Duck:
        async def checkpoint(self):
            state["checkpoints"] += 1

    monkeypatch.setattr(runner_mod.settings, "BACKEND_BASE_URL", "http://backend:8000")
    # the auto-import is services.backend_import.import_session_candidates (one implementation)
    monkeypatch.setattr(backend_import, "BackendAdapter", Adapter)
    monkeypatch.setattr(backend_import, "snapshot_repo", lambda: repo)
    monkeypatch.setattr(backend_import, "validate_snapshot", lambda s: ["bad"] if s.get("invalid") else [])
    monkeypatch.setattr(backend_import, "get_duck", lambda: Duck())
    monkeypatch.setattr(provenance, "pipeline_principal_name", lambda: "pipeline")
    state["repo"] = repo
    return state


async def test_auto_import_skips_when_already_done_or_not_trading_day(auto_import):
    runner_mod.state().last_auto_import_date = SESSION
    await runner_mod._auto_import_if_needed(SESSION)
    runner_mod.state().last_auto_import_date = None
    await runner_mod._auto_import_if_needed("2026-12-19")      # Saturday
    assert "args" not in auto_import


async def test_auto_import_skips_without_backend_url(auto_import, monkeypatch):
    monkeypatch.setattr(runner_mod.settings, "BACKEND_BASE_URL", "")
    await runner_mod._auto_import_if_needed(SESSION)
    assert "args" not in auto_import


async def test_auto_import_outside_window(auto_import):
    p = _clock(_at(9, 30))
    try:
        await runner_mod._auto_import_if_needed(SESSION)
    finally:
        p.stop()
    assert "args" not in auto_import


async def test_auto_import_imports_and_marks_done(auto_import):
    ctx = {"installation_id": "i", "environment": "paper", "account_ref": "a", "strategy_id": "ALT-ORB-01",
           "strategy_version": "1", "config_digest": "c", "session_id": "sid", "session_date": SESSION,
           "data_feed": "iex", "source_type": "PAPER_ACTUAL"}
    auto_import["snaps"] = [
        {"snapshot_id": "new", "snapshot_type": "CANDIDATES", "context": ctx, "quality": "COMPLETE",
         "payload": {"candidates": []}},
        {"no_id": True}, {"snapshot_id": "bad", "invalid": True}, {"snapshot_id": "dup"},
        {"snapshot_id": "conf"}, {"snapshot_id": "err"},
    ]
    p = _clock(_at(9, 40))
    try:
        await runner_mod._auto_import_if_needed(SESSION)
    finally:
        p.stop()
    assert auto_import["args"] == ("CANDIDATES", SESSION)
    rows = auto_import["repo"].rows
    assert [r["snapshot_id"] for r in rows] == ["new", "dup", "conf", "err"]
    first = rows[0]
    assert first["produced_by"] == "pipeline" and first["source_ref"] == "backend"
    assert first["strategy_id"] == "ALT-ORB-01" and first["session_id"] == "sid" and first["quality"] == "COMPLETE"
    assert rows[1]["quality"] == "PARTIAL" and rows[1]["snapshot_type"] == ""
    assert auto_import["checkpoints"] == 1
    assert runner_mod.state().last_auto_import_date == SESSION


async def test_auto_import_nothing_created_allows_retry(auto_import):
    auto_import["snaps"] = [{"snapshot_id": "dup"}]
    p = _clock(_at(9, 40))
    try:
        await runner_mod._auto_import_if_needed(SESSION)
    finally:
        p.stop()
    assert auto_import["checkpoints"] == 0 and runner_mod.state().last_auto_import_date is None


@pytest.mark.parametrize("snaps,exc", [([], None), (None, RuntimeError("backend down"))])
async def test_auto_import_empty_or_failing_backend(auto_import, snaps, exc):
    auto_import["snaps"], auto_import["raise"] = snaps, exc
    p = _clock(_at(9, 40))
    try:
        await runner_mod._auto_import_if_needed(SESSION)
    finally:
        p.stop()
    assert runner_mod.state().last_auto_import_date is None


# ── _run_premarket_scan_if_needed: idempotency probe ────────────────────────

def _probe(monkeypatch, response):
    real = httpx.AsyncClient
    seen = []

    def factory(*a, **kw):
        def handler(req):
            seen.append(req)
            return response if not callable(response) else response(req)
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(runner_mod.httpx, "AsyncClient", factory)
    return seen


async def test_premarket_scan_existing_good_record_marks_slot_done(monkeypatch):
    prev = {"status": "COMPLETE", "metrics": {"scan_slot": "early", "min_price": 5.0},
            "typed_output": {"candidates": [{"symbol": "A", "close": 10.0, "gap_pct": 3.0}]}}
    seen = _probe(monkeypatch, httpx.Response(200, json={"items": [prev]}))
    p = _clock(_at(8, 30))
    try:
        with patch("alt_agi.adapters.tradingview_screener.scan_filters_look_broken", return_value=False), \
             patch("alt_agi.pipeline.runner.DeterministicSkillRunner") as cls:
            await runner_mod._run_premarket_scan_if_needed(SESSION, "http://agi", "tok")
    finally:
        p.stop()
    assert runner_mod.state().last_premarket_scan_date == f"{SESSION}:early"
    cls.assert_not_called()
    params = dict(seen[0].url.params)
    assert params["typed_output_type"] == "PremktScanResult" and params["session_date"] == SESSION
    assert seen[0].headers["Authorization"] == "Bearer tok"


async def test_premarket_scan_late_slot_reruns_over_early_record(monkeypatch):
    prev = {"status": "COMPLETE", "metrics": {"scan_slot": "early"}, "typed_output": {"candidates": []}}
    _probe(monkeypatch, httpx.Response(200, json={"items": [prev]}))
    p = _clock(_at(9, 20))
    try:
        with patch("alt_agi.adapters.tradingview_screener.scan_filters_look_broken", return_value=False), \
             patch("alt_agi.pipeline.runner.DeterministicSkillRunner") as cls:
            cls.return_value.run_premarket_scan.return_value = {"intelligence_id": "late"}
            await runner_mod._run_premarket_scan_if_needed(SESSION, "http://agi", "tok")
    finally:
        p.stop()
    cls.return_value.run_premarket_scan.assert_called_once_with(refresh=True)
    assert runner_mod.state().last_premarket_scan_date == f"{SESSION}:late"


async def test_premarket_scan_probe_error_and_runner_failure(monkeypatch):
    def boom(req):
        raise httpx.ConnectError("down", request=req)

    _probe(monkeypatch, boom)
    p = _clock(_at(8, 30))
    try:
        with patch("alt_agi.pipeline.runner.DeterministicSkillRunner") as cls:
            cls.return_value.run_premarket_scan.side_effect = RuntimeError("tv down")
            await runner_mod._run_premarket_scan_if_needed(SESSION, "http://agi", "tok")
    finally:
        p.stop()
    assert runner_mod.state().last_premarket_scan_date is None


async def test_premarket_scan_skips_outside_window_and_non_trading_day():
    for dt in (_at(7, 59), datetime(2026, 12, 19, 8, 30, tzinfo=ET)):
        p = _clock(dt)
        try:
            with patch("alt_agi.pipeline.runner.DeterministicSkillRunner") as cls:
                await runner_mod._run_premarket_scan_if_needed(SESSION, "http://agi", "tok")
        finally:
            p.stop()
        cls.assert_not_called()


# ── eligibility (premarket) ─────────────────────────────────────────────────

@pytest.mark.parametrize("result,raises", [
    ({"skipped": True}, None), ({"status": "COMPLETE"}, None), ({"created": False}, None),
    (None, RuntimeError("boom")),
])
async def test_eligibility_in_window(result, raises):
    p = _clock(_at(9, 20))
    try:
        with patch("alt_agi.pipeline.runner.DeterministicSkillRunner") as cls:
            if raises:
                cls.return_value.run_eligibility.side_effect = raises
            else:
                cls.return_value.run_eligibility.return_value = result
            await runner_mod._run_eligibility_if_needed(SESSION, "http://agi", "tok")
    finally:
        p.stop()
    cls.return_value.run_eligibility.assert_called_once()
    ctx = cls.call_args.kwargs["strategy_context"]
    assert ctx["strategy_id"] == runner_mod.MARKET_WIDE_STRATEGY_ID


async def test_eligibility_outside_window_and_holiday():
    for dt in (_at(9, 29), datetime(2026, 12, 25, 9, 20, tzinfo=ET)):
        p = _clock(dt)
        try:
            with patch("alt_agi.pipeline.runner.DeterministicSkillRunner") as cls:
                await runner_mod._run_eligibility_if_needed(SESSION, "http://agi", "tok")
        finally:
            p.stop()
        cls.assert_not_called()


# ── eligibility halt refresh job ────────────────────────────────────────────

def test_halt_refresh_slot():
    cases = [(_at(9, 29), None), (_at(9, 37), f"{SESSION}:09:35"), (_at(15, 59), f"{SESSION}:15:55"),
             (_at(16, 0), None), (datetime(2026, 12, 19, 10, 0, tzinfo=ET), None),
             (datetime(2026, 12, 24, 13, 5, tzinfo=ET), None)]          # early close 13:00
    for dt, expected in cases:
        p = _clock(dt)
        try:
            assert runner_mod._halt_refresh_slot(SESSION) == expected, dt
        finally:
            p.stop()


async def test_halt_refresh_job_success_and_created():
    with patch("alt_agi.pipeline.runner.DeterministicSkillRunner") as cls:
        cls.return_value.run_eligibility_halt_refresh.return_value = {"created": True, "halt_changes": ["X"]}
        await runner_mod._eligibility_halt_refresh_job(SESSION, "http://agi", "tok", f"{SESSION}:09:35")
    assert runner_mod.state().last_eligibility_halt_slot == f"{SESSION}:09:35"


async def test_halt_refresh_job_timeout_abandons_executor(monkeypatch):
    monkeypatch.setattr(runner_mod, "HALT_REFRESH_TIMEOUT_SECONDS", 0.05)
    import threading
    release = threading.Event()
    with patch("alt_agi.pipeline.runner.DeterministicSkillRunner") as cls:
        cls.return_value.run_eligibility_halt_refresh.side_effect = lambda: release.wait(5)
        await runner_mod._eligibility_halt_refresh_job(SESSION, "http://agi", "tok", f"{SESSION}:09:35")
    release.set()
    assert runner_mod.state().last_eligibility_halt_slot is None
    assert runner_mod.state().halt_executor is None


async def test_halt_refresh_job_error_keeps_slot_open():
    with patch("alt_agi.pipeline.runner.DeterministicSkillRunner") as cls:
        cls.return_value.run_eligibility_halt_refresh.side_effect = RuntimeError("feed down")
        await runner_mod._eligibility_halt_refresh_job(SESSION, "http://agi", "tok", f"{SESSION}:09:35")
    assert runner_mod.state().last_eligibility_halt_slot is None


async def test_halt_refresh_not_spawned_twice(monkeypatch):
    monkeypatch.setattr(runner_mod, "_halt_refresh_slot", lambda today: f"{today}:09:35")
    pending = asyncio.get_running_loop().create_future()
    runner_mod.state().halt_refresh_task = pending
    spawned = MagicMock()
    monkeypatch.setattr(runner_mod.event_bus, "spawn", spawned)
    await runner_mod._run_eligibility_halt_refresh_if_needed(SESSION, "b", "t")
    spawned.assert_not_called()
    pending.cancel()
    runner_mod.state().last_eligibility_halt_slot = f"{SESSION}:09:35"
    runner_mod.state().halt_refresh_task = None
    await runner_mod._run_eligibility_halt_refresh_if_needed(SESSION, "b", "t")
    spawned.assert_not_called()


# ── poll job (scheduler) ────────────────────────────────────────────────────

async def test_poll_job_counts_errors_and_stops_on_cancel(monkeypatch):
    calls = {"n": 0}

    async def poll():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("poll exploded")
        raise asyncio.CancelledError

    monkeypatch.setattr(runner_mod, "_poll_and_run", poll)
    runner_mod.on_poll_start()
    assert runner_mod.get_status()["enabled"] is True
    await runner_mod.poll_job()
    with pytest.raises(asyncio.CancelledError):
        await runner_mod.poll_job()
    st = runner_mod.get_status()
    assert st["enabled"] is False and st["last_error"] == "poll exploded" and st["total_errors"] == 1
