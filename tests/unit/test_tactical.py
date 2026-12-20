"""Stay or rotate only when the stored rule has enough daily closes."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from alt_agi.analytics.tactical import build_tactical_signal
from alt_agi.contracts.tactical import TacticalRule

_RULE = TacticalRule.model_validate(
    {
        "risk_symbol": "SPY",
        "defensive_symbol": "BIL",
        "lookback_sessions": 2,
        "threshold": "0",
    }
)


def test_a_positive_trailing_return_stays_and_a_negative_one_names_the_stored_sleeve():
    stay = build_tactical_signal(
        rule=_RULE,
        bars=[
            {"session_date": "2026-12-16", "close": "100"},
            {"session_date": "2026-12-17", "close": "110"},
            {"session_date": "2026-12-18", "close": "121"},
        ],
    )
    assert stay["trailing_return"] == "0.21"
    assert stay["decision"] == "stay"
    assert stay["clean"] is True
    rotate = build_tactical_signal(
        rule=_RULE,
        bars=[
            {"session_date": "2026-12-16", "close": "100"},
            {"session_date": "2026-12-17", "close": "100"},
            {"session_date": "2026-12-18", "close": "90"},
        ],
    )
    assert rotate["decision"] == "rotate"
    assert rotate["defensive_symbol"] == "BIL"
    assert rotate["clean"] is False


def test_too_few_closes_leave_the_decision_unspecified():
    signal = build_tactical_signal(rule=_RULE, bars=[{"session_date": "2026-12-18", "close": "100"}])
    assert signal["decision"] == "unspecified"
    assert signal["trailing_return"] is None
    assert signal["clean"] is False


def test_the_signal_is_not_a_market_regime_record():
    text = "\n".join(
        path.read_text()
        for path in (
            Path("alt_agi/analytics/tactical.py"),
            Path("alt_agi/contracts/tactical.py"),
            Path("skills/allocation-review/SKILL.md"),
        )
    )
    assert "MarketRegimeAssessment" not in text
    assert "orb_implications" not in text
    with_threshold = TacticalRule(risk_symbol="SPY", defensive_symbol="IEF", lookback_sessions=1, threshold=Decimal("0"))
    assert with_threshold.risk_symbol != with_threshold.defensive_symbol
