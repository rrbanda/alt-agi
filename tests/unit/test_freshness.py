"""Freshness evaluation vs. premarket deadlines + Prometheus gauges."""
from __future__ import annotations

from datetime import datetime

from prometheus_client import REGISTRY

from alt_agi import observability
from alt_agi.market_calendar import ET
from alt_agi.ops.freshness import evaluate, update_gauges

DAY = "2026-12-16"   # Wednesday, trading day


def _ts(hh: int, mm: int, day: str = DAY) -> float:
    y, m, d = (int(x) for x in day.split("-"))
    return datetime(y, m, d, hh, mm, tzinfo=ET).timestamp()


def _intel(iid, tot, hh, mm, status="COMPLETE", slot=None, snap=None, digest=None):
    return {"intelligence_id": iid, "typed_output_type": tot, "status": status, "recorded_ts": _ts(hh, mm),
            "scan_slot": slot, "candidate_snapshot_id": snap, "candidate_content_digest": digest,
            "environment": "public", "strategy_id": "ALT-ORB-01"}


def _snap(sid, hh, mm, digest):
    return {"snapshot_id": sid, "content_digest": digest, "recorded_ts": _ts(hh, mm),
            "environment": "paper", "strategy_id": "ALT-ORB-01"}


def _by(result):
    return {c["check"]: c for c in result["checks"]}


def test_mixed_statuses_after_open():
    intel = [
        _intel("regime-1", "MarketRegimeAssessment", 8, 50),
        _intel("evcal-1", "EventCalendar", 9, 5),                          # after 09:00 deadline
        _intel("scan-early", "PremktScanResult", 8, 5, slot="early"),
        _intel("elig-1", "EligibilityAssessment", 9, 20, status="INSUFFICIENT_DATA"),
        _intel("rank-1", "CandidateRanking", 9, 38, snap="snap-a"),
        _intel("rank-x", "CandidateRanking", 9, 39, digest="dig-c"),         # matched by digest
    ]
    snaps = [_snap("snap-a", 9, 36, "dig-a"), _snap("snap-b", 9, 30, "dig-b"), _snap("snap-c", 9, 37, "dig-c")]
    now = datetime(2026, 12, 16, 9, 40, tzinfo=ET)
    res = evaluate(DAY, now, intel, snaps)
    by = _by(res)
    assert res["is_trading_day"] is True
    assert by["premarket_regime"]["status"] == "OK"
    assert by["premarket_regime"]["age_seconds"] == 50 * 60
    assert by["event_calendar"]["status"] == "LATE"
    assert by["premarket_scan"]["status"] == "OK"
    assert by["premarket_rescan_late"]["status"] == "MISSING"
    assert by["eligibility"]["status"] == "DEGRADED"
    rk = {r["snapshot_id"]: r for r in res["rankings"]}
    assert rk["snap-a"]["status"] == "OK" and rk["snap-a"]["lag_seconds"] == 120
    assert rk["snap-b"]["status"] == "MISSING"        # 10 min, no ranking
    assert rk["snap-c"]["status"] == "OK" and rk["snap-c"]["ranking_intelligence_id"] == "rank-x"
    assert by["ranking"]["status"] == "MISSING"
    assert res["overall"] == "MISSING"
    assert by["event_calendar"]["deadline_utc"] == "2026-12-16T14:00:00+00:00"


def test_pending_before_deadlines_and_no_snapshot():
    now = datetime(2026, 12, 16, 8, 10, tzinfo=ET)
    res = evaluate(DAY, now, [], [])
    by = _by(res)
    assert {by[k]["status"] for k in ("premarket_regime", "event_calendar", "premarket_scan",
                                      "premarket_rescan_late", "eligibility")} == {"PENDING"}
    assert by["ranking"]["status"] == "NOT_EXPECTED"
    assert res["overall"] == "PENDING"


def test_ranking_pending_inside_sla():
    now = datetime(2026, 12, 16, 9, 38, tzinfo=ET)
    res = evaluate(DAY, now, [], [_snap("s", 9, 36, "d")])
    assert res["rankings"][0]["status"] == "PENDING"


def test_late_ranking():
    now = datetime(2026, 12, 16, 10, 0, tzinfo=ET)
    res = evaluate(DAY, now, [_intel("r", "CandidateRanking", 9, 45, snap="s")], [_snap("s", 9, 36, "d")])
    assert res["rankings"][0]["status"] == "LATE" and res["rankings"][0]["lag_seconds"] == 540


def test_weekend_is_not_a_session():
    now = datetime(2026, 12, 19, 10, 0, tzinfo=ET)
    res = evaluate("2026-12-19", now, [], [])
    assert res["overall"] == "NOT_A_SESSION"
    assert {c["status"] for c in res["checks"]} == {"NOT_A_SESSION"}


def test_update_gauges_exports_metrics():
    now = datetime(2026, 12, 16, 9, 40, tzinfo=ET)
    res = evaluate(DAY, now, [_intel("regime-1", "MarketRegimeAssessment", 9, 0)], [])
    update_gauges(res)
    get = REGISTRY.get_sample_value
    assert get("altagi_expected_record_missing", {"type": "premarket_scan"}) == 1
    assert get("altagi_expected_record_late", {"type": "premarket_regime"}) == 1
    assert get("altagi_record_age_seconds", {"type": "premarket_regime"}) == 40 * 60
    assert get("altagi_record_age_seconds", {"type": "premarket_scan"}) == -1
    assert get("altagi_trading_session_today") == 1


def test_job_and_provider_metrics():
    observability.mark_job_failure("unit_job")
    observability.mark_job_failure("unit_job")
    assert REGISTRY.get_sample_value("altagi_pipeline_job_consecutive_failures", {"task": "unit_job"}) == 2
    observability.mark_job_success("unit_job")
    assert REGISTRY.get_sample_value("altagi_pipeline_job_consecutive_failures", {"task": "unit_job"}) == 0
    assert REGISTRY.get_sample_value("altagi_pipeline_job_last_success_timestamp_seconds", {"task": "unit_job"}) > 0
    before = REGISTRY.get_sample_value("altagi_provider_requests_total",
                                       {"provider": "unit_prov", "outcome": "error"}) or 0
    observability.record_provider_call("unit_prov", ok=False)
    assert REGISTRY.get_sample_value("altagi_provider_requests_total",
                                     {"provider": "unit_prov", "outcome": "error"}) == before + 1


def test_pipeline_error_streak_collector(monkeypatch):
    from alt_agi.pipeline import runner
    log = runner.state().run_log
    saved = list(log)
    log.clear()
    from alt_agi.market_calendar import session_date_et
    today = session_date_et()
    log.extend([
        {"status": "complete", "completed_at": "2026-12-15T14:36:00+00:00", "session_date": today},
        {"status": "error", "session_date": today}, {"status": "timeout", "session_date": today},
        {"status": "skipped", "session_date": today}, {"status": "error", "session_date": today},
    ])
    try:
        assert REGISTRY.get_sample_value("altagi_pipeline_consecutive_errors") == 3
        assert REGISTRY.get_sample_value("altagi_pipeline_last_success_timestamp_seconds") == \
            datetime.fromisoformat("2026-12-15T14:36:00+00:00").timestamp()
        # errors of an earlier session never count toward today's streak
        log.clear()
        log.extend([{"status": "error", "session_date": "2000-01-03"}] * 6
                   + [{"status": "error", "session_date": today}])
        assert REGISTRY.get_sample_value("altagi_pipeline_consecutive_errors") == 1
    finally:
        log.clear()
        log.extend(saved)


def test_backup_timestamp_from_manifest(tmp_path):
    import json
    for name, created in [("alt-agi-20261214T213000Z", "2026-12-14T21:30:00+00:00"),
                          ("alt-agi-20261215T213000Z", "2026-12-15T21:30:00+00:00")]:
        (tmp_path / name).mkdir()
        (tmp_path / name / "manifest.json").write_text(json.dumps({"created_at": created}))
    (tmp_path / "not-a-backup").mkdir()
    assert observability.newest_backup_timestamp(str(tmp_path)) == \
        datetime.fromisoformat("2026-12-15T21:30:00+00:00").timestamp()
    assert observability.newest_backup_timestamp(str(tmp_path / "missing")) is None


def test_last_scheduled_backup_slot_skips_weekends_and_holidays():
    from alt_agi.market_calendar import ET as _ET
    f = observability.last_scheduled_backup
    # Monday 10:00 → previous Friday 16:30 (so a weekend never looks like a missed backup)
    assert f(datetime(2026, 12, 21, 10, 0, tzinfo=_ET), "16:30") == datetime(2026, 12, 18, 16, 30, tzinfo=_ET).timestamp()
    # Wednesday 17:00 → same day 16:30
    assert f(datetime(2026, 12, 16, 17, 0, tzinfo=_ET), "16:30") == datetime(2026, 12, 16, 16, 30, tzinfo=_ET).timestamp()
    # Saturday after Christmas → Thursday Dec 24 (Christmas Day closed)
    assert f(datetime(2026, 12, 26, 9, 0, tzinfo=_ET), "16:30") == datetime(2026, 12, 24, 16, 30, tzinfo=_ET).timestamp()
    assert f(datetime(2026, 12, 26, 9, 0, tzinfo=_ET), "bad") is None
