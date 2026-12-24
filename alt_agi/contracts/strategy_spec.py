"""StrategySpec: an approved strategy idea, the input of codegen and of the sandboxed trial.

Mirrors alt-backend ``contracts/strategy-spec.schema.json`` (``altoguarda.strategy-spec.v1``;
tests/unit/test_strategy_spec.py keeps the two in step). One daily strategy, a pass rule chosen
from a fixed template whose overrides may only tighten its floors, and test vectors the
generated code must reproduce. Windows and cost floors belong to the template, never to a spec.
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_ID = "altoguarda.strategy-spec.v1"
RESERVED_PACKAGES = frozenset({"alt_swing_01", "d2_balanced_trend", "registry"})
# The template's floors: an override must be at least this strict (alt-backend backtest/strategy_sim/trial.py).
TEMPLATE_FLOORS: dict[str, dict[str, float]] = {
    "beat-cash-v1": {
        "cagr_margin_vs_bil": 0.03,
        "max_drawdown": -0.15,
        "max_turnover": 10.0,
        "min_deflated_sharpe": 0.95,
        "holdout_years_above_bil": 2,
    },
}

_Number = float
MAX_CLOSES = 2000
GENERATOR_ARGS = 3
MAX_THEN = 500
Series = list[_Number] | dict[str, Any]


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Universe(_Strict):
    kind: Literal["instruments", "stocks"]
    instruments: list[Annotated[str, Field(pattern=r"^[A-Z][A-Z.]{0,9}$")]] = Field(default_factory=list, max_length=20)
    stock_filters: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _shape(self) -> Universe:
        if len(set(self.instruments)) != len(self.instruments):
            msg = "universe.instruments must be unique"
            raise ValueError(msg)
        if self.kind == "instruments" and not self.instruments:
            msg = "an instruments universe names at least one instrument"
            raise ValueError(msg)
        return self


_Rule = Annotated[str, Field(max_length=500)]


class Rules(_Strict):
    review: str | None = Field(default=None, max_length=300)
    signals: list[_Rule] = Field(min_length=1)
    entries: list[_Rule]
    exits: list[_Rule]
    sizing: str = Field(max_length=500)
    risk: str | None = Field(default=None, max_length=500)
    building_blocks: list[Annotated[str, Field(pattern=r"^app\.strategy_sdk\.[a-z_]+\.[a-z_]+$")]] = Field(
        default_factory=list
    )


class Overrides(_Strict):
    cagr_margin_vs_bil: float | None = Field(default=None, ge=0.03)
    max_drawdown: float | None = Field(default=None, ge=-0.15, le=0)
    max_turnover: float | None = Field(default=None, gt=0, le=10)
    min_deflated_sharpe: float | None = Field(default=None, ge=0.95, le=1)
    holdout_years_above_bil: int | None = Field(default=None, ge=2, le=3)
    beat_equal_risk_blend: Literal[True] | None = None
    must_survive_stress: Literal[True] | None = None


class PassRule(_Strict):
    template: Literal["beat-cash-v1"]
    overrides: Overrides = Field(default_factory=Overrides)


class Expect(_Strict):
    rebalance: dict[str, Annotated[float, Field(ge=0, le=1)]] | None = None
    enter: list[str] | None = None
    exit: list[str] | None = None
    no_decision: Literal[True] | None = None

    @model_validator(mode="after")
    def _some(self) -> Expect:
        if all(v is None for v in (self.rebalance, self.enter, self.exit, self.no_decision)):
            msg = "expect needs at least one of rebalance, enter, exit, no_decision"
            raise ValueError(msg)
        return self


def _series_ok(value: Any) -> bool:
    if isinstance(value, list):
        return 1 <= len(value) <= MAX_CLOSES and all(isinstance(x, int | float) for x in value)
    if not isinstance(value, dict) or set(value) - {"linear", "geometric", "then"}:
        return False
    gens = [k for k in ("linear", "geometric") if k in value]
    if len(gens) != 1:
        return False
    gen = value[gens[0]]
    then = value.get("then", [])
    return (
        isinstance(gen, list)
        and len(gen) == GENERATOR_ARGS
        and all(isinstance(x, int | float) for x in gen)
        and isinstance(then, list)
        and len(then) <= MAX_THEN
    )


class TestVector(_Strict):
    __test__ = False  # not a pytest class

    name: str = Field(max_length=200)
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    instruments: dict[str, Any] = Field(default_factory=dict)
    stocks: dict[str, Any] = Field(default_factory=dict)
    cash: float | None = Field(default=None, gt=0)
    expect: Expect

    @model_validator(mode="after")
    def _series(self) -> TestVector:
        for sym, s in {**self.instruments, **self.stocks}.items():
            if not _series_ok(s):
                msg = f"vector {self.name!r}: series for {sym} must be closes or a linear/geometric generator"
                raise ValueError(msg)
        return self


class Source(_Strict):
    idea_id: str
    research_report_id: str | None = None
    preregistration: str | None = None


class StrategySpec(_Strict):
    schema_: Literal["altoguarda.strategy-spec.v1"] = Field(alias="schema")
    strategy_id: str = Field(pattern=r"^[a-z][a-z0-9-]{2,48}$")
    package: str = Field(pattern=r"^[a-z][a-z0-9_]{2,48}$")
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    hypothesis: str = Field(min_length=20, max_length=2000)
    cadence: Literal["daily"]
    universe: Universe
    rules: Rules
    params: dict[str, float | int | str | bool] = Field(default_factory=dict, max_length=30)
    pass_rule: PassRule
    test_vectors: list[TestVector] = Field(min_length=2, max_length=30)
    source: Source

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    @model_validator(mode="after")
    def _package(self) -> StrategySpec:
        if self.package in RESERVED_PACKAGES:
            msg = f"package {self.package!r} is reserved"
            raise ValueError(msg)
        return self

    def document(self) -> dict[str, Any]:
        """The JSON document alt-backend validates (``schema`` key, no unset optionals)."""
        return self.model_dump(mode="json", by_alias=True, exclude_unset=True, exclude_none=True)

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.document(), sort_keys=True).encode()).hexdigest()[:16]


def relaxed_overrides(spec: StrategySpec) -> list[str]:
    """Overrides that are looser than the template's floors (always empty for a valid spec: the field
    bounds enforce it; kept as an explicit check the service runs before approval)."""
    floors = TEMPLATE_FLOORS[spec.pass_rule.template]
    o = spec.pass_rule.overrides
    out = []
    looser_if_lower = ("cagr_margin_vs_bil", "max_drawdown", "min_deflated_sharpe", "holdout_years_above_bil")
    for key in looser_if_lower:
        value = getattr(o, key)
        if value is not None and value < floors[key]:
            out.append(key)
    if o.max_turnover is not None and o.max_turnover > floors["max_turnover"]:
        out.append("max_turnover")
    return out
