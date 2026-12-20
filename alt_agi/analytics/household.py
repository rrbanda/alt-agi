"""Assemble a household review from checks that were already stored.

A missing check stays unset. The review does not mark that account clean.
"""

from __future__ import annotations

from typing import Any

from alt_agi.contracts.household import AccountStatus, Household, HouseholdReview


def build_household_review(*, household: Household, clean: dict[str, bool]) -> dict[str, Any]:
    """Return the stored typed output. ``clean`` is keyed by the account's strategy_id."""
    rows = [
        AccountStatus(
            account_id=account.account_id,
            strategy_id=account.strategy_id,
            clean=clean[account.strategy_id] if account.strategy_id in clean else None,
        )
        for account in household.accounts
    ]
    review = HouseholdReview(
        household_id=household.household_id,
        accounts=rows,
        clean=all(row.clean is True for row in rows),
    )
    return review.model_dump(mode="json")
