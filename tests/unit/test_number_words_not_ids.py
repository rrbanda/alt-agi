"""Issue #178: hyphenated number-words in plain English are not data ids."""

from __future__ import annotations

from alt_agi.agent_tier.evidence.exposure import text_tokens


def test_number_words_identify_nothing():
    text = "GILD was 2-ranked, held 5-minute bars over a 20-day window and a 10-session streak"
    assert text_tokens(text) == {"GILD"}


def test_real_ids_and_tickers_stay_distinctive():
    toks = text_tokens("record market-regime-2026-12-22, run agr_62eb952b75, digest 9f3a1c77e2b4 and MU")
    assert {"market-regime-2026-12-22", "agr_62eb952b75", "9f3a1c77e2b4", "MU"} <= toks
