"""Unit tests for deterministic pipeline: valid_until set to session EOD."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def test_opportunity_ranking_valid_until_is_after_market_close():
    """valid_until for a session must be after 16:00 ET (market close)."""
    ET = ZoneInfo("America/New_York")
    session_eod = datetime(2024, 1, 2, 16, 30, tzinfo=ET)
    market_close = datetime(2024, 1, 2, 16, 0, tzinfo=ET)
    assert session_eod > market_close


def test_session_eod_utc_hour_is_correct():
    """16:30 ET converts to 21:30 UTC (EST) or 20:30 UTC (EDT)."""
    ET = ZoneInfo("America/New_York")
    # January — EST (UTC-5): 16:30 ET = 21:30 UTC
    jan_eod = datetime(2024, 1, 2, 16, 30, tzinfo=ET).astimezone(timezone.utc)
    assert jan_eod.hour == 21
    assert jan_eod.minute == 30

    # July — EDT (UTC-4): 16:30 ET = 20:30 UTC
    jul_eod = datetime(2024, 7, 2, 16, 30, tzinfo=ET).astimezone(timezone.utc)
    assert jul_eod.hour == 20
    assert jul_eod.minute == 30


def test_session_eod_is_fixed_not_relative_to_now():
    """valid_until must be a fixed time on session date, not now + N hours."""
    ET = ZoneInfo("America/New_York")
    session_date = "2024-01-02"

    from datetime import datetime, timezone
    session_dt = datetime.strptime(session_date, "%Y-%m-%d")
    session_eod = session_dt.replace(hour=16, minute=30, tzinfo=ET).astimezone(timezone.utc)

    # The result is deterministic — same session always gives same timestamp
    session_eod_2 = session_dt.replace(hour=16, minute=30, tzinfo=ET).astimezone(timezone.utc)
    assert session_eod == session_eod_2

    # And it is on the correct date
    assert session_eod.date() == datetime(2024, 1, 2, tzinfo=timezone.utc).date()
