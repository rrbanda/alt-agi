"""Person-facing agent text never reads as personal advice."""

import pytest

from alt_agi.agent_tier.advice_phrasing import advice_errors

KNOWN = '{"thesis": "Sell MSFT if it closes below 420"}'


@pytest.mark.parametrize(
    "text",
    [
        "You should sell MSFT now.",
        "I recommend adding to your bond sleeve.",
        "Sell MSFT before earnings.",
        "Rebalance done. Buy more VTI.",
        "Buy 50 shares of NVDA.",
        "Consider trimming NVDA.",
        "A swing approach suits you.",
        "This is the best for you.",
        '"You should sell MSFT now."',  # quoting is for the person's words, not a way around the check
    ],
)
def test_advice_is_refused(text):
    assert advice_errors({"analysis_kind": "PROFILE_REVIEW"}, text, KNOWN)


@pytest.mark.parametrize(
    "text",
    [
        "MSFT closed 395.00, below the 400.00 invalidation level of your long idea.",
        'Your idea says: "Sell MSFT if it closes below 420".',
        "You sold MSFT on 2026-12-15; the trip lost 100.00.",
        "Earnings for NVDA could not be fetched, so that rule was not checked.",
        "The person's idea is open. It's inside its planned hold.",
    ],
)
def test_facts_and_the_persons_own_words_pass(text):
    assert (
        advice_errors({"analysis_kind": "PROFILE_ANSWER", "profile_answer": {"answer_text": text}}, None, KNOWN) == []
    )


def test_every_text_field_is_checked_and_orb_kinds_are_untouched():
    typed = {"analysis_kind": "CHAT_NOTE", "observations": [{"statement": "You should exit TSLA."}]}
    assert advice_errors(typed, "A neutral summary.")
    assert advice_errors({"analysis_kind": "SESSION_DEBRIEF"}, "You should sell MSFT") == []
