"""Issue #179: a number written with a scale word in the evidence grounds the same phrase."""

from __future__ import annotations

from alt_agi.agent_tier.evidence.grounding import number_supported, payload_values, text_numbers


def _supported(text: str, evidence) -> bool:
    [n] = text_numbers(text)
    return number_supported(n, payload_values(evidence))


def test_same_scaled_phrase_in_evidence_grounds_the_text():
    assert _supported("a $1.6 billion buyback", "Company announces $1.6 billion buyback")
    assert _supported("a $1.6 billion buyback", "raised 1.6B in the offering")
    assert _supported("$250 million of notes", {"headline": "prices $250 million senior notes"})


def test_a_bare_number_still_does_not_ground_a_scaled_claim():
    assert not _supported("a $1.6 billion buyback", "shares rose 1.6% on the day")
    assert not _supported("a $1.6 billion buyback", {"ratio": 1.6})


def test_raw_values_still_ground_scaled_text():
    assert _supported("a $1.6 billion buyback", {"amount": 1600000000})
