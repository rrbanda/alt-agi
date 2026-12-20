"""Evaluate an advisory profile's rules and open ideas (pure, deterministic; no I/O, no LLM).

``evaluate`` returns a ``ProfileCheck`` document. Every rule kind has one evaluator
(``profile_rules_trading`` / ``profile_rules_portfolio``); a rule that needs a fact the check
could not fetch is ``unknown`` and the gap is named.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from alt_agi.analytics import profile_rules_portfolio as portfolio
from alt_agi.analytics import profile_rules_trading as trading
from alt_agi.analytics.profile_ideas import idea_results
from alt_agi.analytics.profile_plan import plan_results
from alt_agi.analytics.profile_rule_kit import CheckInputs
from alt_agi.contracts.profile_check import ProfileCheck, RuleResult

__all__ = ["CheckInputs", "evaluate"]

_EVALUATORS: dict[str, Callable[[Any, CheckInputs], list[RuleResult]]] = {
    "loss_limit": trading._loss_limit,
    "stand_down_names": trading._stand_down,
    "flat_into_events": trading._flat_into_events,
    "macro_blackout": trading._macro_blackout,
    "max_weight": portfolio._max_weight,
    "target_allocation": portfolio._target_allocation,
    "min_income": portfolio._min_income,
    "covered_calls_only": trading._covered_calls,
    "premium_budget": trading._premium_budget,
    "trend_filter": portfolio._trend_filter,
    "contribution_plan": portfolio._contribution_plan,
    "household": portfolio._household,
}


def evaluate(x: CheckInputs) -> dict[str, Any]:
    """The ``ProfileCheck`` document (JSON-ready) for this profile, day, book, ideas and facts."""
    results: list[RuleResult] = []
    for rule in x.profile.rules:
        results += _EVALUATORS[rule.kind](rule, x)
    results += idea_results(x.ideas, x.book, x.facts, x.on)
    results += plan_results(x.profile.plan, x.book, x.facts, x.on)
    counts = {s: sum(1 for r in results if r.status == s) for s in ("ok", "attention", "breach", "unknown")}
    check = ProfileCheck(
        strategy_id=x.profile.strategy_id,
        template=x.profile.template,
        session_date=x.on,
        results=results,
        counts=counts,
        data_gaps=sorted(set(x.facts.gaps)),
        clean=all(r.status == "ok" for r in results),
    )
    return check.model_dump(mode="json")
