"""The drawdown plan is shown back when the person's own trigger is hit."""

from datetime import date
from decimal import Decimal

from alt_agi.analytics.profile_facts import Facts
from alt_agi.analytics.profile_plan import plan_results
from alt_agi.contracts.book import BookPosition, EquityBook
from alt_agi.contracts.profile import ProfilePlan

BOOK = EquityBook(cash=Decimal(0), positions=[BookPosition(symbol="VTI", quantity=Decimal(10), side="long")])
ON = date(2026, 12, 18)


def _facts(closes: list[int]) -> Facts:
    days = [date(2026, 12, d) for d in range(19 - len(closes), 19)]
    return Facts(closes={"VTI": [(d, Decimal(c)) for d, c in zip(days, closes, strict=True)]})


def test_the_plan_applies_at_the_persons_trigger():
    plan = ProfilePlan(drawdown_plan="keep buying", drawdown_trigger_pct=Decimal(15))
    [hit] = plan_results(plan, BOOK, _facts([300, 320, 270]), ON)
    assert hit.status == "attention" and hit.values["drawdown_pct"] == "15.62" and "your drawdown plan" in hit.summary
    [calm] = plan_results(plan, BOOK, _facts([300, 320, 300]), ON)
    assert calm.status == "ok" and calm.values["drawdown_pct"] == "6.25"


def test_no_trigger_no_look_and_missing_closes_are_unknown():
    assert plan_results(ProfilePlan(drawdown_plan="hold"), BOOK, _facts([300]), ON) == []
    [gap] = plan_results(ProfilePlan(drawdown_trigger_pct=Decimal(10)), BOOK, Facts(), ON)
    assert gap.status == "unknown"
