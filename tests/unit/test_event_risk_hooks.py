"""Runner hooks for event-calendar / eligibility: windows, once-per-day, failure metrics."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import patch

import pytest
from prometheus_client import REGISTRY

from alt_agi.market_calendar import ET
from alt_agi.pipeline import runner as R


class _FakeDT(datetime):
    fixed: datetime

    @classmethod
    def now(cls, tz=None):
        return cls.fixed if tz is None else cls.fixed.astimezone(tz)


def _at(hh, mm, day=(2026, 12, 16)):
    _FakeDT.fixed = datetime(*day, hh, mm, tzinfo=ET)
    return patch("alt_agi.pipeline.runner.datetime", _FakeDT)


@pytest.fixture(autouse=True)
def _reset():
    R.state().last_event_calendar_key = None
    R.state().last_premarket_scan_date = None
    yield
    R.state().last_event_calendar_key = None
    R.state().last_premarket_scan_date = None


async def test_event_calendar_waits_for_scan_until_0845():
    calls = []
    with patch.object(R.DeterministicSkillRunner, "run_event_calendar",
                      lambda self, refresh=False: calls.append(refresh) or {"status": "COMPLETE"}):
        with _at(8, 10):
            await R._run_event_calendar_if_needed("2026-12-16", "http://x", "t")
        assert calls == []                       # no scan yet, before 08:45
        with _at(8, 46):
            await R._run_event_calendar_if_needed("2026-12-16", "http://x", "t")
        assert calls == [False]
        with _at(8, 50):
            await R._run_event_calendar_if_needed("2026-12-16", "http://x", "t")
        assert calls == [False]                  # early slot done
        with _at(9, 16):
            await R._run_event_calendar_if_needed("2026-12-16", "http://x", "t")
        assert calls == [False, True]            # late refresh once
        with _at(9, 20):
            await R._run_event_calendar_if_needed("2026-12-16", "http://x", "t")
        assert calls == [False, True]


async def test_event_calendar_runs_early_when_scan_ready_and_skips_weekends():
    calls = []
    R.state().last_premarket_scan_date = "2026-12-16:early"
    with patch.object(R.DeterministicSkillRunner, "run_event_calendar",
                      lambda self, refresh=False: calls.append(refresh) or {"status": "COMPLETE"}):
        with _at(8, 5):
            await R._run_event_calendar_if_needed("2026-12-16", "http://x", "t")
        with _at(8, 5, day=(2026, 12, 19)):     # Saturday
            await R._run_event_calendar_if_needed("2026-12-19", "http://x", "t")
        with _at(9, 40):                          # after window
            R.state().last_event_calendar_key = None
            await R._run_event_calendar_if_needed("2026-12-16", "http://x", "t")
    assert calls == [False]


async def test_event_calendar_failure_retries_and_counts():
    def boom(self, refresh=False):
        raise RuntimeError("api down")
    with patch.object(R.DeterministicSkillRunner, "run_event_calendar", boom), _at(8, 50):
        await R._run_event_calendar_if_needed("2026-12-16", "http://x", "t")
        await R._run_event_calendar_if_needed("2026-12-16", "http://x", "t")
    assert R.state().last_event_calendar_key is None
    assert REGISTRY.get_sample_value("altagi_pipeline_job_consecutive_failures", {"task": "event_calendar"}) >= 2


async def test_eligibility_window():
    calls = []
    with patch.object(R.DeterministicSkillRunner, "run_eligibility",
                      lambda self: calls.append(1) or {"status": "COMPLETE"}):
        with _at(9, 0):
            await R._run_eligibility_if_needed("2026-12-16", "http://x", "t")
        with _at(9, 20):
            await R._run_eligibility_if_needed("2026-12-16", "http://x", "t")
        with _at(9, 29):
            await R._run_eligibility_if_needed("2026-12-16", "http://x", "t")
    assert calls == [1]
