"""A swing hold calendar keeps events inside the intended hold and drops the rest."""

from __future__ import annotations

from decimal import Decimal

from alt_agi.analytics.hold_calendar import build_hold_calendar
from alt_agi.contracts.swing import SwingIdea

_IDEA = SwingIdea.model_validate(
    {
        "symbol": "MSFT",
        "thesis": "Trend is intact after the pullback.",
        "hold_start": "2026-12-18",
        "hold_end": "2027-01-15",
        "invalidation": "Close back under the pullback low.",
    }
)


def test_an_event_outside_the_hold_is_dropped_and_the_gap_is_open_minus_prior_close():
    calendar = build_hold_calendar(
        idea=_IDEA.model_copy(
            update={
                "sector_overlap": True,
                "trend": "up",
                "relative_strength": True,
                "prior_close": Decimal("100"),
                "session_open": Decimal("102.5"),
            }
        ),
        events=[
            {"label": "earnings", "date": "2026-12-20"},
            {"label": "after the hold", "date": "2027-02-01"},
        ],
        position_open=True,
    )
    assert calendar["events_inside_hold"] == [{"label": "earnings", "event_date": "2026-12-20"}]
    assert calendar["overnight_gap"] == "2.5"
    assert calendar["clean"] is False
    assert "opening_range" not in calendar


def test_no_position_and_no_event_inside_the_hold_is_clean():
    calendar = build_hold_calendar(
        idea=_IDEA.model_copy(update={"sector_overlap": False, "trend": "flat", "relative_strength": False}),
        events=[{"label": "later", "date": "2027-03-01"}],
        position_open=False,
    )
    assert calendar["events_inside_hold"] == []
    assert calendar["overnight_gap"] is None
    assert calendar["clean"] is True


def test_a_swing_idea_rejects_an_order_and_a_reversed_hold():
    from pydantic import ValidationError

    try:
        SwingIdea.model_validate({**_IDEA.model_dump(mode="json"), "order": {"side": "buy"}})
    except ValidationError as exc:
        assert "order" in str(exc)
    else:
        raise AssertionError("an order on a swing idea must be rejected")
    try:
        SwingIdea.model_validate({**_IDEA.model_dump(mode="json"), "hold_end": "2026-12-01"})
    except ValidationError as exc:
        assert "hold_end" in str(exc)
    else:
        raise AssertionError("a hold that ends before it starts must be rejected")
