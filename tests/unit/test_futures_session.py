"""An index-futures session is a template. It is not the equity premarket scan."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from alt_agi.analytics.futures_session import build_futures_session
from alt_agi.contracts.book import EquityBook
from alt_agi.services.provenance import OPERATIONAL_TYPED_OUTPUTS

_ROOT = Path(__file__).parents[2]
_DAY = date(2026, 12, 18)


def test_the_template_is_not_an_opening_range_record_and_the_scan_does_not_name_it():
    assert "FuturesSession" not in OPERATIONAL_TYPED_OUTPUTS
    scan = (_ROOT / "alt_agi/pipeline/skills/premarket.py").read_text()
    chain = (_ROOT / "alt_agi/pipeline/snapshot_chain.py").read_text()
    assert "ALT-FUT-01" not in scan
    assert "ALT-FUT-01" not in chain
    assert re.fullmatch(r"^[A-Z.^-]{1,10}$", "ES")
    assert re.fullmatch(r"^[A-Z.^-]{1,10}$", "NQ")


def test_a_print_in_the_overnight_closes_only_its_blackout_and_a_fill_is_a_trade():
    book = EquityBook.model_validate(
        {
            "cash": "10000",
            "positions": [],
            "fills": [
                {
                    "fill_id": "f1",
                    "symbol": "ES",
                    "side": "buy",
                    "quantity": "1",
                    "price": "5000",
                    "filled_at": "2026-12-18T15:00:00Z",
                }
            ],
        }
    )
    session = build_futures_session(
        root="ES",
        session_date=_DAY,
        blackout_minutes=5,
        prints=[{"label": "CPI", "at": "2026-12-18T13:30:00Z"}],
        book=book,
    )
    assert session["windows"][0]["label"] == "overnight"
    assert session["windows"][0]["start"].startswith("2026-12-17T18:00:00")
    assert session["windows"][1]["end"].startswith("2026-12-18T16:00:00")
    assert session["closed_windows"][0]["label"] == "CPI"
    assert session["closed_windows"][0]["start"].startswith("2026-12-18T08:25:00")
    assert session["closed_windows"][0]["end"].startswith("2026-12-18T08:35:00")
    assert session["cash_open_closed"] is False
    assert session["traded"] is True
    assert session["clean"] is False
    assert "orb_implications" not in session


def test_a_print_on_the_cash_open_closes_that_open_and_an_untouched_book_is_clean():
    session = build_futures_session(
        root="NQ",
        session_date=_DAY,
        blackout_minutes=5,
        prints=[{"label": "claims", "at": "2026-12-18T14:30:00Z"}],
        book=None,
    )
    assert session["cash_open_closed"] is True
    assert session["traded"] is False
    assert session["position_open"] is False
    assert session["clean"] is True


def test_a_print_outside_the_session_is_dropped():
    session = build_futures_session(
        root="RTY",
        session_date=_DAY,
        blackout_minutes=5,
        prints=[{"label": "later", "at": "2026-12-19T15:00:00Z"}],
        book=None,
    )
    assert session["closed_windows"] == []
    assert session["cash_open_closed"] is False
