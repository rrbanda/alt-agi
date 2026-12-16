"""Pipeline circuit breaker, dedicated executor, and provider timeouts."""
from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

import alt_agi.pipeline.runner as runner_mod
from alt_agi.config import settings
from alt_agi.pipeline.deterministic import DeterministicSkillRunner, PipelineDeadlineExceeded


def _runner(deadline=None):
    return DeterministicSkillRunner(
        base_url="http://unused", token="t", strategy_context={}, session_date="2026-12-16",
        timeout=1.0, deadline=deadline,
    )


def test_post_refused_after_deadline():
    r = _runner(deadline=time.monotonic() - 0.01)
    with patch("alt_agi.pipeline.deterministic.httpx.post") as post:
        with pytest.raises(PipelineDeadlineExceeded):
            r._post("/v1/intelligence", {"x": 1})
    post.assert_not_called()


def test_post_refused_after_cancel():
    r = _runner(deadline=time.monotonic() + 60)
    r.cancel()
    with patch("alt_agi.pipeline.deterministic.httpx.post") as post:
        with pytest.raises(PipelineDeadlineExceeded):
            r._post("/v1/intelligence", {"x": 1})
    post.assert_not_called()


def test_post_allowed_before_deadline():
    r = _runner(deadline=time.monotonic() + 60)
    resp = MagicMock(is_success=True)
    resp.json.return_value = {"ok": True}
    with patch("alt_agi.pipeline.deterministic.httpx.post", return_value=resp) as post:
        assert r._post("/v1/intelligence", {"x": 1}) == {"ok": True}
    post.assert_called_once()


@pytest.mark.asyncio
async def test_circuit_breaker_discards_late_results(monkeypatch):
    """A skill that outlives the deadline must not publish, and the run is marked timeout."""
    monkeypatch.setattr(settings, "PIPELINE_MAX_RUNTIME_SECONDS", 1)
    monkeypatch.setattr(settings, "AGENT_URL", "")
    monkeypatch.setattr(settings, "PIPELINE_NEMOTRON_URL", "")
    runner_mod.shutdown_executor()
    thread_names: list[str] = []
    published: list[str] = []
    finished = threading.Event()

    def slow_regime(self):
        thread_names.append(threading.current_thread().name)
        time.sleep(1.5)
        try:
            return self._post("/v1/intelligence", {"late": True})
        finally:
            finished.set()

    def fast_catalyst(self, symbols):
        thread_names.append(threading.current_thread().name)
        return {"created": True}

    resp = MagicMock(is_success=True)
    resp.json.side_effect = lambda: published.append("x") or {}
    snap = {"snapshot_id": "s1", "context": {"strategy_id": "ALT-ORB-01"},
            "payload": {"candidates": [{"symbol": "NVDA"}]}}

    with patch.object(DeterministicSkillRunner, "run_market_regime", slow_regime), \
         patch.object(DeterministicSkillRunner, "run_catalyst_research", fast_catalyst), \
         patch("alt_agi.pipeline.deterministic.httpx.post", return_value=resp) as post:
        t0 = time.monotonic()
        await runner_mod._run_pipeline_for_snapshot(snap, "http://unused", "t", "2026-12-16")
        elapsed = time.monotonic() - t0
        assert finished.wait(3)
    assert elapsed < 1.4                       # stopped waiting at the deadline
    post.assert_not_called()                   # late result was never published
    assert published == []
    entry = runner_mod._run_log[-1]
    assert entry["status"] == "timeout"
    assert all(n.startswith("pipeline") for n in thread_names)
    runner_mod.shutdown_executor()


def test_pipeline_executor_is_bounded_and_dedicated(monkeypatch):
    monkeypatch.setattr(settings, "PIPELINE_EXECUTOR_WORKERS", 3)
    runner_mod.shutdown_executor()
    ex = runner_mod.get_executor()
    assert ex._max_workers == 3
    assert ex._thread_name_prefix == "pipeline"
    assert runner_mod.get_executor() is ex
    runner_mod.shutdown_executor()


def test_pipeline_uses_pipeline_token(monkeypatch):
    monkeypatch.setattr(settings, "API_TOKEN", "legacy-xxxxxxxxxxxxxxxx")
    monkeypatch.setattr(settings, "PIPELINE_API_TOKEN", "")
    assert settings.pipeline_token == "legacy-xxxxxxxxxxxxxxxx"
    monkeypatch.setattr(settings, "PIPELINE_API_TOKEN", "pipeline-yyyyyyyyyyyyyyyy")
    assert settings.pipeline_token == "pipeline-yyyyyyyyyyyyyyyy"


def test_yfinance_history_gets_timeout(monkeypatch):
    from alt_agi.adapters import yahoo_finance

    monkeypatch.setattr(settings, "YAHOO_TIMEOUT_SECONDS", 7.5)
    ticker = MagicMock()
    ticker.history.return_value = pd.DataFrame()
    with patch("yfinance.Ticker", return_value=ticker):
        yahoo_finance._fetch_bars_sync("SPY", 10)
        yahoo_finance._fetch_intraday_sync("SPY", "5m", 1)
        yahoo_finance._fetch_ah_data_sync("SPY", "2026-12-16")
    assert ticker.history.call_count == 3
    assert all(c.kwargs.get("timeout") == 7.5 for c in ticker.history.call_args_list)
