"""NYSE calendar — verified against the official NYSE holiday schedule.

Sources: nyse.com/markets/hours-calendars (2026, 2027) and the NYSE 2024-12-30
press release closing markets on 2025-01-09 (National Day of Mourning).
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest

from alt_agi.market_calendar import (
    easter_sunday,
    is_trading_day,
    next_trading_day,
    nyse_holidays,
    previous_trading_day,
    session_date_et,
)

NYSE_2025 = {
    date(2025, 1, 1), date(2025, 1, 9), date(2025, 1, 20), date(2025, 2, 17),
    date(2025, 4, 18), date(2025, 5, 26), date(2025, 6, 19), date(2025, 7, 4),
    date(2025, 9, 1), date(2025, 11, 27), date(2025, 12, 25),
}
NYSE_2026 = {
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
    date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
    date(2026, 11, 26), date(2026, 12, 25),
}
NYSE_2027 = {
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26),
    date(2027, 5, 31), date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6),
    date(2027, 11, 25), date(2027, 12, 24),
}


@pytest.mark.parametrize("year,expected", [(2025, NYSE_2025), (2026, NYSE_2026), (2027, NYSE_2027)])
def test_holidays_match_official_nyse_calendar(year, expected):
    assert set(nyse_holidays(year)) == expected


def test_easter_computus_known_years():
    assert easter_sunday(2024) == date(2024, 3, 31)
    assert easter_sunday(2025) == date(2025, 4, 20)
    assert easter_sunday(2026) == date(2026, 4, 5)
    assert easter_sunday(2027) == date(2027, 3, 28)
    assert easter_sunday(2038) == date(2038, 4, 25)


def test_saturday_new_year_not_observed():
    # Jan 1 2028 is a Saturday: NYSE observes no holiday and is open Fri Dec 31 2027.
    assert date(2027, 12, 31) not in nyse_holidays(2027)
    assert is_trading_day(date(2027, 12, 31))
    assert not any(d.month == 1 and d.day <= 3 for d in nyse_holidays(2028))


def test_sunday_new_year_observed_monday():
    # Jan 1 2023 was a Sunday -> closed Monday Jan 2 2023.
    assert date(2023, 1, 2) in nyse_holidays(2023)


def test_is_trading_day_weekends_and_holidays():
    assert is_trading_day("2026-12-16")            # Wednesday
    assert not is_trading_day("2026-12-19")        # Saturday
    assert not is_trading_day("2026-12-25")        # Christmas (Friday)
    assert not is_trading_day(date(2026, 7, 3))    # Independence Day observed
    assert is_trading_day(date(2026, 11, 27))      # day after Thanksgiving (early close, still a session)


def test_next_and_previous_trading_day_skip_holidays():
    assert next_trading_day("2026-12-24") == date(2026, 12, 28)  # Thu -> skip Fri holiday + weekend
    assert next_trading_day("2026-04-02") == date(2026, 4, 6)    # skip Good Friday + weekend
    assert next_trading_day("2025-01-08") == date(2025, 1, 10)   # skip Carter day of mourning
    assert next_trading_day("2026-12-16") == date(2026, 12, 17)
    assert previous_trading_day("2026-12-28") == date(2026, 12, 24)


def test_session_date_is_eastern_not_utc():
    # 2026-12-17 02:30 UTC is still 2026-12-16 21:30 ET.
    late_evening = datetime(2026, 12, 17, 2, 30, tzinfo=timezone.utc)
    assert session_date_et(late_evening) == "2026-12-16"
    # Summer (EDT, UTC-4): 2026-07-07 03:59 UTC == 2026-07-06 23:59 ET.
    assert session_date_et(datetime(2026, 7, 7, 3, 59, tzinfo=timezone.utc)) == "2026-07-06"
    with pytest.raises(ValueError):
        session_date_et(datetime(2026, 1, 1, 12, 0))


@pytest.mark.asyncio
async def test_pipeline_poll_skips_non_trading_day():
    import alt_agi.pipeline.runner as runner_mod

    with patch.object(runner_mod, "session_date_et", return_value="2026-12-25"), \
         patch.object(runner_mod, "_auto_import_if_needed", new=AsyncMock()) as imp, \
         patch.object(runner_mod, "_run_premarket_scan_if_needed", new=AsyncMock()) as scan:
        await runner_mod._poll_and_run()
    imp.assert_not_called()
    scan.assert_not_called()


@pytest.mark.asyncio
async def test_pipeline_poll_runs_on_trading_day():
    import alt_agi.pipeline.runner as runner_mod

    with patch.object(runner_mod, "session_date_et", return_value="2026-12-16"), \
         patch.object(runner_mod, "_auto_import_if_needed", new=AsyncMock()) as imp, \
         patch.object(runner_mod, "_run_premarket_scan_if_needed", new=AsyncMock()) as scan, \
         patch("alt_agi.pipeline.runner.httpx.AsyncClient", side_effect=RuntimeError("no network")):
        await runner_mod._poll_and_run()
    imp.assert_awaited_once_with("2026-12-16")
    assert scan.await_args.args[0] == "2026-12-16"


@pytest.mark.asyncio
async def test_auto_import_skips_holiday():
    import alt_agi.pipeline.runner as runner_mod

    with patch.object(runner_mod.settings, "BACKEND_BASE_URL", "http://backend"), \
         patch("alt_agi.adapters.backend.BackendAdapter") as adapter:
        await runner_mod._auto_import_if_needed("2026-11-26")  # Thanksgiving
    adapter.assert_not_called()
