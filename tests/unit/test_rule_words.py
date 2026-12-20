"""Every number in an agent-drafted rule must be one the person wrote."""

from alt_agi.analytics.rule_words import rule_numbers, unspoken_numbers, words_numbers


def test_numbers_in_the_persons_words():
    assert {str(n) for n in words_numbers("stop at $1,200 or 2.5% down, 60/40")} == {"1.2E+3", "2.5", "6E+1", "4E+1"}
    assert words_numbers("VTI and BND, no numbers") == set()


def test_numbers_inside_rules_ignore_symbols_dates_and_flags():
    rule = {"kind": "target_allocation", "targets": {"VTI": "60", "BND": "40"}, "band_pct": "5", "strict": True,
            "until": "2027-01-27"}  # fmt: skip
    assert {f"{n:f}" for n in rule_numbers(rule)} == {"60", "40", "5"}


def test_unspoken_numbers_name_what_the_person_did_not_say():
    rules = [{"kind": "max_weight", "max_pct": "20.0"}, {"kind": "loss_limit", "amount": "500"}]
    assert unspoken_numbers(rules, "no position above 20%") == ["500"]
    assert unspoken_numbers(rules, "no position above 20% and stop after losing $500") == []
