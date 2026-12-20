"""Single registry of ``typed_output_type`` values (refactoring plan, Phase 1 step 8).

One ``TypedOutputSpec`` per typed output says:

* ``model`` — the Pydantic model that validates ``typed_output`` at write time
  (``POST /v1/intelligence``; COMPLETE records only);
* ``category`` — ``operational`` (consumed by the order path / shared market-wide:
  deterministic producers only), ``advisory`` (agent-tier analyses and experiments: the
  only types an agent principal may publish) or ``general`` (any non-agent writer);
* ``market_wide`` — PUBLIC_OBSERVATION records of this type are strategy-neutral (one per
  session, stamped ``strategy_id="__market__"``);
* ``writers`` — derived from the category: ``deterministic`` / ``any`` / ``non_agent``.

The historical names (``MARKET_WIDE_TYPED_OUTPUT_TYPES`` in contracts.core,
``ADVISORY_TYPED_OUTPUTS`` / ``OPERATIONAL_TYPED_OUTPUTS`` in api.provenance, the validator
map and the valid-type set in api.intelligence) are thin aliases derived from this table.

Models are referenced lazily by name so contracts.core can import this module without an
import cycle (contracts.core defines most of the models).
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pydantic import BaseModel


class TypedOutputCategory(StrEnum):
    OPERATIONAL = "operational"
    ADVISORY = "advisory"
    GENERAL = "general"


class TypedOutputWriters(StrEnum):
    DETERMINISTIC = "deterministic"  # DETERMINISTIC_PRODUCERS principals only
    ANY = "any"  # any write-scoped principal, agents included
    NON_AGENT = "non_agent"  # any write-scoped principal except AGENT_PRINCIPALS


_WRITERS = {
    TypedOutputCategory.OPERATIONAL: TypedOutputWriters.DETERMINISTIC,
    TypedOutputCategory.ADVISORY: TypedOutputWriters.ANY,
    TypedOutputCategory.GENERAL: TypedOutputWriters.NON_AGENT,
}

_CORE = "alt_agi.contracts.core"
_ADVISORY = "alt_agi.contracts.advisory"
_HAZARD = "alt_agi.contracts.hazard"
_SWING = "alt_agi.contracts.swing"
_EVENT = "alt_agi.contracts.event_exposure"
_SHORT = "alt_agi.contracts.short_thesis"
_FUTURES = "alt_agi.contracts.futures_session"
_OPTION = "alt_agi.contracts.option_book"
_FUND = "alt_agi.contracts.fundamental"
_INCOME = "alt_agi.contracts.income"
_ALLOC = "alt_agi.contracts.allocation"
_TACT = "alt_agi.contracts.tactical"
_RETIRE = "alt_agi.contracts.retirement"
_HOUSE = "alt_agi.contracts.household"


@dataclass(frozen=True)
class TypedOutputSpec:
    name: str
    category: TypedOutputCategory
    module: str = _CORE
    market_wide: bool = False

    @property
    def writers(self) -> TypedOutputWriters:
        return _WRITERS[self.category]

    @property
    def model(self) -> type[BaseModel]:
        return _resolve(self.module, self.name)


@cache
def _resolve(module: str, name: str) -> type[BaseModel]:
    return getattr(importlib.import_module(module), name)


_OP = TypedOutputCategory.OPERATIONAL
_ADV = TypedOutputCategory.ADVISORY
_GEN = TypedOutputCategory.GENERAL

TYPED_OUTPUT_SPECS: dict[str, TypedOutputSpec] = {
    s.name: s
    for s in (
        # Operational: shared market-wide or consumed by the ORB worker.
        TypedOutputSpec("MarketRegimeAssessment", _OP, market_wide=True),
        TypedOutputSpec("CatalystAssessment", _OP),
        TypedOutputSpec("CandidateRanking", _OP),
        TypedOutputSpec("PremktScanResult", _OP, market_wide=True),
        TypedOutputSpec("EventCalendar", _OP, market_wide=True),
        TypedOutputSpec("EligibilityAssessment", _OP, market_wide=True),
        # Nothing produces these today; reserving them stops any other writer from
        # publishing sizing / signal-like records the order path might come to trust.
        TypedOutputSpec("TradeSignal", _OP),
        TypedOutputSpec("PositionSizeRecommendation", _OP),
        # Advisory: the agent tier's outputs (never supersede operational records).
        TypedOutputSpec("AdvisoryAnalysis", _ADV, module=_ADVISORY),
        TypedOutputSpec("ExecutionAnalysis", _ADV),
        TypedOutputSpec("PerformanceEvaluation", _ADV),
        TypedOutputSpec("ExperimentSpecification", _ADV),
        TypedOutputSpec("ExperimentResult", _ADV),
        # General: any non-agent writer.
        TypedOutputSpec("SessionHazard", _GEN, module=_HAZARD),
        TypedOutputSpec("HoldCalendar", _GEN, module=_SWING),
        TypedOutputSpec("EventExposure", _GEN, module=_EVENT),
        TypedOutputSpec("CoverNote", _GEN, module=_SHORT),
        TypedOutputSpec("FuturesSession", _GEN, module=_FUTURES),
        TypedOutputSpec("OptionExposure", _GEN, module=_OPTION),
        TypedOutputSpec("PremiumCycle", _GEN, module=_OPTION),
        TypedOutputSpec("FundamentalReview", _GEN, module=_FUND),
        TypedOutputSpec("IncomeReview", _GEN, module=_INCOME),
        TypedOutputSpec("AllocationDrift", _GEN, module=_ALLOC),
        TypedOutputSpec("TacticalSignal", _GEN, module=_TACT),
        TypedOutputSpec("PlanCheck", _GEN, module=_RETIRE),
        TypedOutputSpec("HouseholdReview", _GEN, module=_HOUSE),
        TypedOutputSpec("PortfolioContext", _GEN),
        TypedOutputSpec("StrategyProfileRecommendation", _GEN),
        TypedOutputSpec("ExecutionProfileRecommendation", _GEN),
    )
}


def typed_output_names(category: TypedOutputCategory | None = None) -> frozenset[str]:
    return frozenset(n for n, s in TYPED_OUTPUT_SPECS.items() if category is None or s.category is category)


OPERATIONAL_TYPED_OUTPUTS = typed_output_names(TypedOutputCategory.OPERATIONAL)
ADVISORY_TYPED_OUTPUTS = typed_output_names(TypedOutputCategory.ADVISORY)
MARKET_WIDE_TYPED_OUTPUT_TYPES = frozenset(n for n, s in TYPED_OUTPUT_SPECS.items() if s.market_wide)


def typed_output_model(name: str) -> type[BaseModel] | None:
    """The validating model for ``name`` (None for unknown or empty types)."""
    spec = TYPED_OUTPUT_SPECS.get(name)
    return spec.model if spec is not None else None
