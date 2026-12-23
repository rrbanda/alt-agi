"""StrategySpec mirrors alt-backend contracts/strategy-spec.schema.json (vendored in tests/data)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from pydantic import ValidationError

from alt_agi.contracts.strategy_spec import TEMPLATE_FLOORS, StrategySpec, relaxed_overrides

SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "data" / "alt_backend_strategy_spec.schema.json")
                    .read_text())
VEC = {"geometric": [400, 0.0005, 260]}
SPEC: dict[str, Any] = {
    "schema": "altoguarda.strategy-spec.v1", "strategy_id": "spy-trend", "package": "spy_trend", "version": "1.0.0",
    "hypothesis": "SPY above its 210-day average beats cash by 3 points a year.", "cadence": "daily",
    "universe": {"kind": "instruments", "instruments": ["SPY"]},
    "rules": {"signals": ["SPY vs SMA"], "entries": ["above"], "exits": ["below"], "sizing": "100%",
              "building_blocks": ["app.strategy_sdk.screens.above_sma"]},
    "params": {"sma_days": 210},
    "pass_rule": {"template": "beat-cash-v1", "overrides": {"max_drawdown": -0.12, "max_turnover": 4}},
    "test_vectors": [
        {"name": "up", "day": "2024-05-30", "instruments": {"SPY": VEC}, "expect": {"rebalance": {"SPY": 1.0}}},
        {"name": "mid", "day": "2024-05-15", "instruments": {"SPY": [1.0, 2.0]}, "expect": {"no_decision": True}},
    ],
    "source": {"idea_id": "idea_0123456789abcdef"},
}
MUTATIONS = [
    lambda s: s["pass_rule"]["overrides"].update(max_drawdown=-0.30),
    lambda s: s["pass_rule"]["overrides"].update(min_deflated_sharpe=0.5),
    lambda s: s["pass_rule"]["overrides"].update(cagr_margin_vs_bil=0.01),
    lambda s: s["pass_rule"]["overrides"].update(max_turnover=50),
    lambda s: s["pass_rule"]["overrides"].update(must_survive_stress=False),
    lambda s: s["pass_rule"].update(template="anything"),
    lambda s: s.update(cadence="intraday"),
    lambda s: s.update(package="registry"),
    lambda s: s.update(package="../evil"),
    lambda s: s.update(windows={"development": ["2020-01-01"]}),
    lambda s: s.update(test_vectors=s["test_vectors"][:1]),
    lambda s: s["universe"].update(instruments=[]),
    lambda s: s["test_vectors"][0].update(expect={}),
    lambda s: s["test_vectors"][0]["instruments"].update(SPY={"sine": [1, 2, 3]}),
]


def _schema_ok(doc: dict[str, Any]) -> bool:
    return not list(jsonschema.Draft202012Validator(SCHEMA, format_checker=jsonschema.FormatChecker())
                    .iter_errors(doc))


def _model_ok(doc: dict[str, Any]) -> bool:
    try:
        StrategySpec.model_validate(doc)
    except ValidationError:
        return False
    return True


def test_spec_matches_the_alt_backend_schema():
    assert _schema_ok(SPEC) and _model_ok(SPEC)
    spec = StrategySpec.model_validate(SPEC)
    assert _schema_ok(spec.document()) and spec.document() == SPEC   # round-trips to the same document
    assert len(spec.digest()) == 16 and spec.digest() == StrategySpec.model_validate(SPEC).digest()
    for mutate in MUTATIONS:
        bad = copy.deepcopy(SPEC)
        mutate(bad)
        assert _schema_ok(bad) == _model_ok(bad) is False, bad
    floors = SCHEMA["properties"]["pass_rule"]["properties"]["overrides"]["properties"]
    assert floors["max_drawdown"]["minimum"] == TEMPLATE_FLOORS["beat-cash-v1"]["max_drawdown"]
    assert floors["max_turnover"]["maximum"] == TEMPLATE_FLOORS["beat-cash-v1"]["max_turnover"]
    assert floors["min_deflated_sharpe"]["minimum"] == TEMPLATE_FLOORS["beat-cash-v1"]["min_deflated_sharpe"]


@pytest.mark.parametrize("override", [{"max_drawdown": -0.2}, {"cagr_margin_vs_bil": 0.0},
                                      {"min_deflated_sharpe": 0.9}, {"max_turnover": 12},
                                      {"holdout_years_above_bil": 1}])
def test_overrides_that_relax_the_template_are_rejected(override):
    bad = copy.deepcopy(SPEC)
    bad["pass_rule"]["overrides"] = override
    with pytest.raises(ValidationError):
        StrategySpec.model_validate(bad)
    tight = copy.deepcopy(SPEC)
    tight["pass_rule"]["overrides"] = {"max_drawdown": -0.1, "cagr_margin_vs_bil": 0.04}
    assert relaxed_overrides(StrategySpec.model_validate(tight)) == []
