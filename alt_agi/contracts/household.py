"""A household of accounts, each linked to one investor profile that already exists.

The review copies the clean flag supplied for each account. It adds no account.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

_ACCOUNT = r"^[a-z0-9-]{1,40}$"
_HOUSEHOLD = r"^hh_[a-z0-9-]{1,40}$"
_STRATEGY = r"^ALT-[A-Z0-9-]{1,40}$"


class HouseholdAccount(BaseModel):
    """One account in the household. ``strategy_id`` is a profile, not a ticker."""

    model_config = ConfigDict(extra="forbid")

    account_id: str = Field(pattern=_ACCOUNT)
    strategy_id: str = Field(pattern=_STRATEGY)


class Household(BaseModel):
    """The accounts a household already contains."""

    model_config = ConfigDict(extra="forbid")

    household_id: str = Field(pattern=_HOUSEHOLD)
    accounts: list[HouseholdAccount] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def one_profile_each(self) -> Household:
        strategies = [row.strategy_id for row in self.accounts]
        labels = [row.account_id for row in self.accounts]
        if len(strategies) != len(set(strategies)):
            msg = "accounts has two rows for the same strategy_id"
            raise ValueError(msg)
        if len(labels) != len(set(labels)):
            msg = "accounts has two rows for the same account_id"
            raise ValueError(msg)
        return self


class AccountStatus(BaseModel):
    """``clean`` is null when no stored check was supplied for that account."""

    model_config = ConfigDict(extra="forbid")

    account_id: str
    strategy_id: str
    clean: bool | None = None


class HouseholdReview(BaseModel):
    """``clean`` when every account's supplied check is clean."""

    model_config = ConfigDict(extra="forbid")

    household_id: str
    accounts: list[AccountStatus]
    clean: bool
