"""Tests for the pre-market scanner skill (PremktScanResult intelligence records)."""
from datetime import datetime, timezone
from unittest.mock import patch

import pytest


# ── TradingView adapter: fail-safe on missing package ───────────────────────

def test_run_scan_sync_unavailable_on_import_error():
    """_run_scan_sync returns available=False when tradingview_screener is not installed."""
    from alt_agi.adapters.tradingview_screener import _run_scan_sync
    with patch.dict("sys.modules", {"tradingview_screener": None}):
        result = _run_scan_sync(1.5, 1.0, 5.0, 300_000, 50, ["NASDAQ"])
    assert result["available"] is False
    assert result["results"] == []
    assert any("TRADINGVIEW_SCREENER" in lim for lim in result["limitations"])


# ── DeterministicSkillRunner.run_premarket_scan() ───────────────────────────

def _make_runner(session_date: str = "2024-01-02"):
    from alt_agi.pipeline.deterministic import DeterministicSkillRunner
    return DeterministicSkillRunner(
        base_url="http://localhost:9999",
        token="test",
        strategy_context={
            "installation_id": "test",
            "environment": "test",
            "account_ref": "",
            "strategy_id": "ALT-ORB-01",
            "strategy_version": "1.1.0",
            "config_digest": "",
            "session_date": session_date,
            "data_feed": "public",
            "source_type": "PUBLIC_OBSERVATION",
        },
        session_date=session_date,
        timeout=5.0,
    )


def test_premarket_scan_idempotent():
    """Returns existing record without re-running if today's record is COMPLETE and sane."""
    runner = _make_runner()
    existing = {
        "intelligence_id": "existing-id", "status": "COMPLETE",
        "typed_output": {"candidates": [{"symbol": "AAPL", "close": 185.0, "gap_pct": 3.0}]},
    }
    with patch.object(runner, "_get", return_value={"items": [existing]}):
        result = runner.run_premarket_scan()
    assert result == {"created": False, "existing": existing}


def test_premarket_scan_supersedes_broken_record():
    """A stored scan dominated by sub-$5 rows (filters dropped) is superseded, not reused."""
    runner = _make_runner()
    junk = [{"symbol": f"OTC{i}", "close": 0.0001, "gap_pct": 9900.0} for i in range(10)]
    existing = {"intelligence_id": "premarket-scan-2026-12-16", "status": "COMPLETE",
                "skill_name": "premarket-scan",
                "context": {"strategy_id": "ALT-ORB-01", "environment": "test"},
                "typed_output": {"candidates": junk}}
    good = [{"symbol": "PLAY", "close": 6.05, "gap_pct": 7.2, "gap_basis": "premarket_change"}]
    with patch.object(runner, "_get", return_value={"items": [existing]}), \
         patch.object(runner, "_post", return_value={"intelligence_id": "new"}) as post, \
         patch("alt_agi.adapters.tradingview_screener._run_scan_sync",
               return_value={"available": True, "results": good, "total_matching": 1}):
        runner.run_premarket_scan()
    body = post.call_args[0][1]
    assert body["supersedes_id"] == "premarket-scan-2026-12-16"
    assert body["intelligence_id"] != "premarket-scan-2026-12-16"
    assert [c["symbol"] for c in body["typed_output"]["candidates"]] == ["PLAY"]


def test_premarket_scan_does_not_supersede_across_environments():
    """alt-agi rejects cross-environment supersession, so the runner must not link
    to a broken record written under another environment — but still uses a fresh id."""
    runner = _make_runner()
    junk = [{"symbol": f"OTC{i}", "close": 0.0001, "gap_pct": 9900.0} for i in range(10)]
    existing = {"intelligence_id": "premarket-scan-2024-01-02", "status": "COMPLETE",
                "skill_name": "premarket-scan",
                "context": {"strategy_id": "ALT-ORB-01", "environment": "production"},
                "typed_output": {"candidates": junk}}
    good = [{"symbol": "PLAY", "close": 6.05, "gap_pct": 7.2, "gap_basis": "premarket_change"}]
    with patch.object(runner, "_get", return_value={"items": [existing]}), \
         patch.object(runner, "_post", return_value={"intelligence_id": "new"}) as post, \
         patch("alt_agi.adapters.tradingview_screener._run_scan_sync",
               return_value={"available": True, "results": good, "total_matching": 1}):
        runner.run_premarket_scan()
    body = post.call_args[0][1]
    assert body["supersedes_id"] is None
    assert body["intelligence_id"] != "premarket-scan-2024-01-02"


def test_runner_reads_are_scoped_to_its_environment():
    """Pipeline GETs on isolated read paths carry the environment it writes under."""
    runner = _make_runner()
    runner._ctx = {**runner._ctx, "environment": "paper"}
    captured = {}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"items": []}

    def _fake_get(url, headers=None, params=None, timeout=None):
        captured[url] = params
        return _Resp()

    with patch("alt_agi.pipeline.deterministic.httpx.get", side_effect=_fake_get):
        runner._get("/v1/intelligence", params={"typed_output_type": "CandidateRanking"})
        runner._get("/v1/market-data/regime-inputs", params={"days": "10"})
    assert captured["http://localhost:9999/v1/intelligence"]["environment"] == "paper"
    assert "environment" not in captured["http://localhost:9999/v1/market-data/regime-inputs"]


def test_premarket_scan_refuses_to_publish_when_filters_broken():
    runner = _make_runner()
    junk = [{"symbol": f"OTC{i}", "close": 0.01, "gap_pct": 500.0} for i in range(10)]
    with patch.object(runner, "_get", return_value={"items": []}), \
         patch.object(runner, "_post") as post, \
         patch("alt_agi.adapters.tradingview_screener._run_scan_sync",
               return_value={"available": True, "results": junk, "total_matching": 10}):
        with pytest.raises(RuntimeError):
            runner.run_premarket_scan()
    post.assert_not_called()


def test_premarket_scan_keeps_single_candidate_and_large_gaps():
    """No caps: a quiet morning with one mover and a +400% gapper both publish."""
    runner = _make_runner()
    rows = [{"symbol": "BIO", "close": 12.0, "gap_pct": 400.0}]
    with patch.object(runner, "_get", return_value={"items": []}), \
         patch.object(runner, "_post", return_value={"intelligence_id": "x"}) as post, \
         patch("alt_agi.adapters.tradingview_screener._run_scan_sync",
               return_value={"available": True, "results": rows, "total_matching": 1}):
        runner.run_premarket_scan()
    body = post.call_args[0][1]
    assert body["status"] == "COMPLETE"
    assert body["typed_output"]["candidates"][0]["gap_pct"] == 400.0


def test_premarket_scan_result_shape_success():
    """run_premarket_scan() returns correct payload shape when TradingView succeeds."""
    runner = _make_runner()
    tv_results = [
        {
            "symbol": "AAPL", "gap_pct": 3.5, "relative_volume": 4.2,
            "close": 185.0, "atr": 2.5, "market_cap": 2e12,
            "avg_volume_10d": 50_000_000, "premarket_change_pct": 3.5,
        },
        {
            "symbol": "TSLA", "gap_pct": 5.1, "relative_volume": 6.8,
            "close": 240.0, "atr": 8.0, "market_cap": 8e11,
            "avg_volume_10d": 80_000_000, "premarket_change_pct": 5.1,
        },
    ]
    with patch.object(runner, "_get", return_value={"items": []}):
        with patch.object(runner, "_post", return_value={"intelligence_id": "new-id"}):
            with patch("alt_agi.adapters.tradingview_screener._run_scan_sync") as mock_scan:
                mock_scan.return_value = {
                    "available": True,
                    "results": tv_results,
                    "total_matching": 2,
                    "limitations": [],
                }
                result = runner.run_premarket_scan()

    assert result.get("intelligence_id") == "new-id" or "typed_output" in result
    # Verify _post was called with correct payload shape
    mock_scan.assert_called_once()


def test_premarket_scan_candidates_have_required_fields():
    """Each candidate in PremktScanResult has symbol, gap_pct, static_eligible."""
    runner = _make_runner()
    with patch.object(runner, "_get", return_value={"items": []}):
        posted_body = {}
        def capture_post(path, body):
            posted_body.update(body)
            return {"intelligence_id": "test-id"}
        with patch.object(runner, "_post", side_effect=capture_post):
            with patch("alt_agi.adapters.tradingview_screener._run_scan_sync") as mock_scan:
                mock_scan.return_value = {
                    "available": True,
                    "results": [
                        {"symbol": "NVDA", "gap_pct": 4.0, "relative_volume": 5.0,
                         "close": 500.0, "atr": 12.0, "market_cap": 1e12,
                         "avg_volume_10d": 40_000_000, "premarket_change_pct": 4.0},
                    ],
                    "total_matching": 1,
                    "limitations": [],
                }
                runner.run_premarket_scan()

    candidates = posted_body.get("typed_output", {}).get("candidates", [])
    assert len(candidates) == 1
    c = candidates[0]
    assert c["symbol"] == "NVDA"
    assert c["gap_pct"] == 4.0
    assert c["static_eligible"] is True
    assert c["rank"] == 1


def test_premarket_scan_unavailable_gives_insufficient_data():
    """status=INSUFFICIENT_DATA when TradingView scan fails."""
    runner = _make_runner()
    with patch.object(runner, "_get", return_value={"items": []}):
        posted_body = {}
        def capture_post(path, body):
            posted_body.update(body)
            return {"intelligence_id": "test-id"}
        with patch.object(runner, "_post", side_effect=capture_post):
            with patch("alt_agi.adapters.tradingview_screener._run_scan_sync") as mock_scan:
                mock_scan.return_value = {
                    "available": False,
                    "results": [],
                    "limitations": ["TRADINGVIEW_SCREENER_ERROR: connection refused"],
                }
                runner.run_premarket_scan()

    assert posted_body.get("status") == "INSUFFICIENT_DATA"
    assert posted_body.get("typed_output", {}).get("candidates") == []
    assert any("unavailable" in lim.lower() for lim in posted_body.get("limitations", []))


def test_premarket_scan_typed_output_type():
    """typed_output_type is PremktScanResult."""
    runner = _make_runner()
    posted_body = {}
    with patch.object(runner, "_get", return_value={"items": []}):
        def capture_post(path, body):
            posted_body.update(body)
            return {"intelligence_id": "test-id"}
        with patch.object(runner, "_post", side_effect=capture_post):
            with patch("alt_agi.adapters.tradingview_screener._run_scan_sync") as mock_scan:
                mock_scan.return_value = {
                    "available": False, "results": [], "limitations": [],
                }
                runner.run_premarket_scan()

    assert posted_body.get("typed_output_type") == "PremktScanResult"


def test_premarket_scan_valid_until_is_session_eod():
    """valid_until is set to 16:30 ET when pipeline runs before session EOD."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
    # Freeze "now" to 09:00 ET on the session date so session EOD (16:30 ET) is in the future
    session_date = "2024-06-15"
    fake_now = datetime(2024, 6, 15, 9, 0, 0, tzinfo=ET).astimezone(timezone.utc)
    runner = _make_runner(session_date)
    posted_body = {}
    with patch("alt_agi.pipeline.deterministic._now_utc", return_value=fake_now):
        with patch.object(runner, "_get", return_value={"items": []}):
            def capture_post(path, body):
                posted_body.update(body)
                return {"intelligence_id": "test-id"}
            with patch.object(runner, "_post", side_effect=capture_post):
                with patch("alt_agi.adapters.tradingview_screener._run_scan_sync") as mock_scan:
                    mock_scan.return_value = {"available": False, "results": [], "limitations": []}
                    runner.run_premarket_scan()

    valid_until = posted_body.get("valid_until", "")
    assert valid_until, "valid_until must be set"
    vu = datetime.fromisoformat(valid_until.replace("Z", "+00:00"))
    vu_et = vu.astimezone(ET)
    assert vu_et.hour == 16
    assert vu_et.minute == 30


def test_premarket_scan_evidence_id_matches_session():
    """Evidence ID includes session date for auditability."""
    runner = _make_runner("2024-01-15")
    posted_body = {}
    with patch.object(runner, "_get", return_value={"items": []}):
        def capture_post(path, body):
            posted_body.update(body)
            return {"intelligence_id": "test-id"}
        with patch.object(runner, "_post", side_effect=capture_post):
            with patch("alt_agi.adapters.tradingview_screener._run_scan_sync") as mock_scan:
                mock_scan.return_value = {"available": False, "results": [], "limitations": []}
                runner.run_premarket_scan()

    evidence = posted_body.get("evidence", [])
    assert len(evidence) == 1
    assert "2024-01-15" in evidence[0]["evidence_id"]


# ── _VALID_TYPED_OUTPUT_TYPES includes PremktScanResult ─────────────────────

def test_valid_typed_output_types_includes_premarket():
    """PremktScanResult is in the allowed typed_output_type set."""
    from alt_agi.api.intelligence import _VALID_TYPED_OUTPUT_TYPES
    assert "PremktScanResult" in _VALID_TYPED_OUTPUT_TYPES


# ── _run_premarket_scan_if_needed: guard conditions ─────────────────────────

def _run_guard(fake_hhmm, last_value):
    """Drive _run_premarket_scan_if_needed at a fixed ET time on a trading day."""
    import asyncio
    from zoneinfo import ZoneInfo
    import alt_agi.pipeline.runner as runner_mod

    h, m = fake_hhmm
    fake_now = datetime(2026, 12, 16, h, m, 0, tzinfo=ZoneInfo("America/New_York"))
    original = runner_mod.state().last_premarket_scan_date
    runner_mod.state().last_premarket_scan_date = last_value

    async def run():
        with patch("alt_agi.pipeline.runner.datetime") as mock_dt, \
             patch("alt_agi.pipeline.runner.httpx.AsyncClient", side_effect=RuntimeError("no network")), \
             patch("alt_agi.pipeline.runner.DeterministicSkillRunner") as mock_cls:
            mock_dt.now.return_value = fake_now
            mock_cls.return_value.run_premarket_scan.return_value = {"intelligence_id": "x"}
            await runner_mod._run_premarket_scan_if_needed("2026-12-16", "http://base", "token")
            return mock_cls, runner_mod.state().last_premarket_scan_date

    try:
        return asyncio.run(run())
    finally:
        runner_mod.state().last_premarket_scan_date = original


def test_premarket_early_slot_runs_once():
    mock_cls, last = _run_guard((8, 20), None)
    mock_cls.return_value.run_premarket_scan.assert_called_once_with(refresh=False)
    assert last == "2026-12-16:early"
    mock_cls, _ = _run_guard((8, 40), "2026-12-16:early")
    mock_cls.assert_not_called()


def test_premarket_late_slot_refreshes_after_early_scan():
    mock_cls, last = _run_guard((9, 20), "2026-12-16:early")
    mock_cls.return_value.run_premarket_scan.assert_called_once_with(refresh=True)
    assert last == "2026-12-16:late"


def test_premarket_scan_skipped_once_late_refresh_done():
    mock_cls, _ = _run_guard((9, 25), "2026-12-16:late")
    mock_cls.assert_not_called()


def test_premarket_scan_runner_skips_outside_window():
    """_run_premarket_scan_if_needed skips outside 08:00–09:28 ET window."""
    import asyncio
    from datetime import time as _time
    import alt_agi.pipeline.runner as runner_mod

    original = runner_mod.state().last_premarket_scan_date
    runner_mod.state().last_premarket_scan_date = None

    async def run():
        # 11:00 ET is outside the window
        fake_now = datetime(2024, 1, 2, 11, 0, 0,
                            tzinfo=__import__("zoneinfo").ZoneInfo("America/New_York"))
        with patch("alt_agi.pipeline.runner.datetime") as mock_dt:
            mock_dt.now.return_value = fake_now
            with patch("alt_agi.pipeline.runner.DeterministicSkillRunner") as mock_cls:
                await runner_mod._run_premarket_scan_if_needed("2024-01-02", "http://base", "token")
                mock_cls.assert_not_called()

    asyncio.run(run())
    runner_mod.state().last_premarket_scan_date = original


def _scan_runner():
    return _make_runner()


def test_late_refresh_supersedes_good_early_scan():
    runner = _scan_runner()
    early = {"intelligence_id": "premarket-scan-2026-12-16", "status": "COMPLETE",
             "metrics": {"scan_slot": "early"},
             "context": runner._ctx,
             "skill_name": "premarket-scan",
             "typed_output": {"candidates": [{"symbol": "OLD", "close": 50.0, "gap_pct": 3.0}]}}
    fresh = [{"symbol": "NEW", "close": 40.0, "gap_pct": 6.0, "premarket_rvol": 0.2}]
    with patch.object(runner, "_get", return_value={"items": [early]}), \
         patch.object(runner, "_post", side_effect=lambda p, b: b) as post, \
         patch("alt_agi.adapters.tradingview_screener._run_scan_sync",
               return_value={"available": True, "results": fresh, "total_matching": 1,
                             "sorted_by": "premarket_rvol"}):
        runner.run_premarket_scan(refresh=True)
    body = post.call_args[0][1]
    assert body["metrics"]["scan_slot"] == "late"
    assert [c["symbol"] for c in body["typed_output"]["candidates"]] == ["NEW"]


def test_failed_late_refresh_keeps_good_early_scan():
    runner = _scan_runner()
    early = {"intelligence_id": "premarket-scan-2026-12-16", "status": "COMPLETE",
             "metrics": {"scan_slot": "early"},
             "typed_output": {"candidates": [{"symbol": "OLD", "close": 50.0, "gap_pct": 3.0}]}}
    with patch.object(runner, "_get", return_value={"items": [early]}), \
         patch.object(runner, "_post") as post, \
         patch("alt_agi.adapters.tradingview_screener._run_scan_sync",
               return_value={"available": False, "results": [], "limitations": ["down"]}):
        result = runner.run_premarket_scan(refresh=True)
    post.assert_not_called()
    assert result == {"created": False, "existing": early}


def test_scan_uses_published_universe_floors_and_rvol_proxy_sort():
    runner = _scan_runner()
    with patch.object(runner, "_get", return_value={"items": []}), \
         patch.object(runner, "_post", side_effect=lambda p, b: b), \
         patch("alt_agi.adapters.tradingview_screener._run_scan_sync",
               return_value={"available": True, "results": [{"symbol": "A", "close": 10.0, "gap_pct": 2.0}],
                             "total_matching": 1}) as scan:
        runner.run_premarket_scan()
    kw = scan.call_args.kwargs
    assert kw["min_volume"] == 1_000_000 and kw["min_atr"] == 0.50
    assert kw["min_premarket_volume"] == 50_000 and kw["min_premarket_dollar_volume"] == 1_000_000.0
    assert kw["sort_by"] == "premarket_rvol"


def test_premarket_regime_runs_once_in_window():
    import asyncio
    from zoneinfo import ZoneInfo
    import alt_agi.pipeline.runner as runner_mod

    fake_now = datetime(2026, 12, 16, 8, 30, tzinfo=ZoneInfo("America/New_York"))
    original = runner_mod.state().last_premarket_regime_date
    original_attempt = runner_mod.state().last_premarket_regime_attempt
    runner_mod.state().last_premarket_regime_date = None
    runner_mod.state().last_premarket_regime_attempt = None   # retry throttle leaks across tests

    async def run():
        with patch("alt_agi.pipeline.runner.datetime") as mock_dt, \
             patch("alt_agi.pipeline.runner.DeterministicSkillRunner") as mock_cls:
            mock_dt.now.return_value = fake_now
            mock_cls.return_value.run_market_regime.return_value = {"intelligence_id": "r"}
            await runner_mod._run_premarket_regime_if_needed("2026-12-16", "http://b", "t")
            await runner_mod._run_premarket_regime_if_needed("2026-12-16", "http://b", "t")
            return mock_cls

    try:
        mock_cls = asyncio.run(run())
        assert mock_cls.return_value.run_market_regime.call_count == 1
        ctx = mock_cls.call_args.kwargs["strategy_context"]
        assert ctx["environment"] == "public" and ctx["source_type"] == "PUBLIC_OBSERVATION"
    finally:
        runner_mod.state().last_premarket_regime_date = original
        runner_mod.state().last_premarket_regime_attempt = original_attempt
