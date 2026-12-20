"""A household review is clean only when every linked account supplied a clean check."""

from __future__ import annotations

from alt_agi.analytics.household import build_household_review
from alt_agi.contracts.household import Household

_HOUSEHOLD = Household.model_validate(
    {
        "household_id": "hh_banda",
        "accounts": [
            {"account_id": "taxable", "strategy_id": "ALT-FUND-01"},
            {"account_id": "ira", "strategy_id": "ALT-RET-01"},
        ],
    }
)


def test_every_clean_check_makes_the_household_clean():
    review = build_household_review(household=_HOUSEHOLD, clean={"ALT-FUND-01": True, "ALT-RET-01": True})
    assert review["clean"] is True
    assert [row["clean"] for row in review["accounts"]] == [True, True]


def test_a_missing_check_stays_unset_and_the_household_is_not_clean():
    review = build_household_review(household=_HOUSEHOLD, clean={"ALT-FUND-01": True})
    by_account = {row["account_id"]: row["clean"] for row in review["accounts"]}
    assert by_account["ira"] is None
    assert review["clean"] is False
