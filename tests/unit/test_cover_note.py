"""A cover note reads the book. It does not call the opening-range catalyst veto."""

from __future__ import annotations

from pathlib import Path

from alt_agi.analytics.cover_note import build_cover_note
from alt_agi.contracts.book import EquityBook

_ROOT = Path(__file__).parents[2]


def test_an_open_short_is_not_clean_and_a_flat_book_is():
    book = EquityBook.model_validate(
        {"cash": "10000", "positions": [{"symbol": "XYZ", "quantity": "10", "side": "short"}], "fills": []}
    )
    assert build_cover_note(symbol="XYZ", book=book)["position_open"] is True
    assert build_cover_note(symbol="XYZ", book=book)["clean"] is False
    assert build_cover_note(symbol="XYZ", book=None)["clean"] is True


def test_a_thesis_rejects_a_locate_and_a_borrow_fee():
    from pydantic import ValidationError

    from alt_agi.contracts.short_thesis import ShortThesis

    base = {
        "symbol": "XYZ",
        "thesis": "The filing overstates the backlog.",
        "cover_trigger": "Guidance is withdrawn.",
    }
    for extra in ("locate", "borrow_fee"):
        try:
            ShortThesis.model_validate({**base, extra: "x"})
        except ValidationError:
            continue
        raise AssertionError(extra)


def test_the_cover_path_does_not_call_the_catalyst_veto():
    text = "\n".join(
        path.read_text()
        for path in (
            _ROOT / "alt_agi/analytics/cover_note.py",
            _ROOT / "alt_agi/services/short_thesis.py",
            _ROOT / "skills/short-thesis/SKILL.md",
            _ROOT / "skills/cover-review/SKILL.md",
        )
    )
    assert "catalyst_vetoes" not in text
    assert "catalyst_veto" not in text
