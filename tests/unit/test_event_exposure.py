"""Event exposure records the flat rule and the past moves it was given."""

from __future__ import annotations

from datetime import date

from alt_agi.analytics.event_exposure import build_event_exposure
from alt_agi.contracts.event_exposure import EventCard

_DAY = date(2026, 12, 18)


def test_a_flat_book_under_an_always_flat_rule_is_clean():
    exposure = build_event_exposure(
        card=EventCard(symbol="MSFT", event_class="earnings", event_date=_DAY, past_moves=[{"session_date": "2026-09-18", "move": "-1.5"}]),
        flat_required=True,
        position_open=False,
    )
    assert exposure["clean"] is True
    assert exposure["past_moves"] == [{"session_date": "2026-09-18", "move": "-1.5"}]
    assert "take" not in exposure


def test_an_open_position_when_flat_is_required_is_not_clean():
    exposure = build_event_exposure(
        card=EventCard(symbol="MSFT", event_class="earnings", event_date=_DAY, past_moves=[]),
        flat_required=True,
        position_open=True,
    )
    assert exposure["clean"] is False
    assert exposure["position_open"] is True


def test_without_a_flat_rule_the_brief_is_not_a_no_op():
    exposure = build_event_exposure(
        card=EventCard(symbol="PFE", event_class="fda", event_date=_DAY, past_moves=[]),
        flat_required=False,
        position_open=False,
    )
    assert exposure["clean"] is False
