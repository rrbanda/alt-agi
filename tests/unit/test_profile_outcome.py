"""Profile outcome math: fills already in the book, never a number the client typed."""

from datetime import date, datetime, UTC
from decimal import Decimal

from alt_agi.agent_tier.clean_no_op import deterministic_check_is_clean
from alt_agi.agent_tier.evidence.grounding import number_errors
from alt_agi.analytics.profile_outcome import profile_verdict, score_outcome
from alt_agi.contracts.book import BookFill, BookPosition, EquityBook
from alt_agi.contracts.journal import ProfileDecision


def _fill(fill_id: str, side: str, price: str, day: str) -> BookFill:
    return BookFill(
        fill_id=fill_id,
        symbol="AAPL",
        side=side,
        quantity=Decimal("10"),
        price=Decimal(price),
        filled_at=datetime.fromisoformat(day),
    )


def test_round_trip_pnl_comes_from_the_fills():
    decision = ProfileDecision(
        action="taken",
        symbol="AAPL",
        side="buy",
        quantity=Decimal("10"),
        decided_at=datetime(2020, 1, 15, tzinfo=UTC),
    )
    book = EquityBook(
        cash=Decimal("1000"),
        positions=[BookPosition(symbol="AAPL", quantity=Decimal("10"), side="long")],
        fills=[
            _fill("b", "buy", "100", "2020-01-15T15:00:00+00:00"),
            _fill("s", "sell", "110", "2020-01-16T15:00:00+00:00"),
        ],
    )
    scored = score_outcome(decision, book, date(2020, 1, 1), date(2020, 1, 31))
    assert scored["status"] == "closed" and scored["realized_pnl"] == "100" and scored["clean"] is False
    claimed = set(scored["fills_used"])
    again = score_outcome(decision, book, date(2020, 1, 1), date(2020, 1, 31), claimed)
    assert again["status"] == "open"


def test_missing_fills_stay_open_and_a_decline_is_clean():
    taken = ProfileDecision(
        action="taken", symbol="AAPL", side="buy", quantity=Decimal("10"), decided_at=datetime(2020, 1, 15, tzinfo=UTC)
    )
    open_row = score_outcome(taken, EquityBook(cash=Decimal("1")), date(2020, 1, 1), date(2020, 1, 31))
    assert open_row["status"] == "open" and open_row["realized_pnl"] is None
    declined = ProfileDecision(
        action="declined", symbol="AAPL", side="none", decided_at=datetime(2020, 1, 15, tzinfo=UTC)
    )
    closed = score_outcome(declined, EquityBook(cash=Decimal("1")), date(2020, 1, 1), date(2020, 1, 31))
    assert closed["clean"] is True and closed["realized_pnl"] == "0"
    posted = {"context": {"strategy_id": "ALT-SWING-01"}, "outcome": closed, "clean": True}
    assert deterministic_check_is_clean(posted) is False
    assert deterministic_check_is_clean(
        {
            "skill_name": "profile-check",
            "model_id": "deterministic",
            "strategy_id": "ALT-SWING-01",
            "typed_output": {"clean": True},
        }
    )


def test_open_window_is_collecting_and_a_stray_number_is_rejected():
    scored = {"status": "closed", "realized_pnl": "100", "window_end": "2099-01-01"}
    assert profile_verdict([scored], today="2026-12-20")["verdict"] == "COLLECTING"
    ended = {"status": "closed", "realized_pnl": "100", "window_end": "2020-01-31"}
    still_open = {"status": "open", "realized_pnl": None, "window_end": "2099-01-01"}
    mixed = profile_verdict([ended, still_open], today="2026-12-20")
    assert mixed["verdict"] == "SCORED" and mixed["realized_pnl"] == "100" and mixed["open_excluded"] == 1
    assert profile_verdict([ended], today="2026-12-20") == {
        "verdict": "SCORED",
        "closed": 1,
        "open_excluded": 0,
        "realized_pnl": "100",
        "reason": "Scored from closed outcomes whose window has ended.",
    }
    body = {
        "summary": "noted",
        "typed_output_type": "AdvisoryAnalysis",
        "evidence": [{"evidence_id": "ev_1"}],
        "typed_output": {
            "analysis_kind": "PROFILE_ANSWER",
            "profile_answer": {"answer_text": "the book shows 12.5", "grounded_in": ["ev_1"]},
        },
    }
    assert any("12.5" in err for err in number_errors(body, {}))
