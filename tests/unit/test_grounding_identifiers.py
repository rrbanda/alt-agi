"""Regression: digits inside identifiers never ground a claim (a "61%" was once accepted
because a SHA-256 content digest contained "…a61d…")."""

from __future__ import annotations

from decimal import Decimal

from alt_agi.agent_tier.evidence.grounding import payload_numbers

DIGEST = "929c45077e00ef10a61dced32f42c1920cbbb886480778a31cc59af4f09f8055"


def test_digests_and_minted_ids_hold_no_numbers():
    payload = {
        "content_digest": DIGEST,
        "canonical_digest": DIGEST,
        "run": "agr_23c63322669040f394cf9f448d4e5aec",
        "evidence_id": "ev_testrun0001_1_c563331a85904390",
        "failure": "tf_23c633226690_4",
    }
    assert payload_numbers(payload) == set()


def test_real_numbers_in_text_still_ground():
    nums = payload_numbers({"t": "revenue up $5.2M, 3R target, 10x volume, 8-K item 2.02", "w": "0.5234"})
    assert {Decimal("5.2"), Decimal("3"), Decimal("10"), Decimal("2.02"), Decimal("0.5234")} <= nums


def test_short_hex_like_words_are_not_identifiers():
    # "a1b2" (too short to be a digest) keeps its numbers; plain words are untouched
    assert {Decimal("1"), Decimal("2")} <= payload_numbers({"code": "rev a1b2"})
