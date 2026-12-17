"""Experiment-loop evaluation: Student t / Welch, verdict rules, evaluation plan, variant validation."""
from __future__ import annotations

import copy
import math
from datetime import date

import pytest

from alt_agi.analytics.experiment_eval import (
    build_evaluation_plan,
    evaluate_arms,
    regularized_incomplete_beta,
    restamp_variant,
    student_t_two_sided_p,
    validate_variant,
    variant_digest,
    welch_test,
)
from alt_agi.contracts.experiments import BacktestArms, ExperimentCatalog

TH = {"min_trades": 1000, "min_oos_trades": 300, "min_delta_r": 0.02, "max_p": 0.05,
      "max_dd_worsening": 0.02, "sharpe_tolerance": 0.05}


# ── Student t / incomplete beta ──────────────────────────────────────────────

@pytest.mark.parametrize("t, df, expected", [
    (2.2281388519649385, 10, 0.05),      # t_{0.975,10}
    (1.8124611228107335, 10, 0.10),      # t_{0.95,10}
    (12.706204736174698, 1, 0.05),       # Cauchy
    (2.0, 5, 0.10194),                   # tables: 0.1019
    (1.959963984540054, 1e7, 0.05),      # → normal
    (0.0, 7, 1.0),
    (-2.2281388519649385, 10, 0.05),     # symmetric
])
def test_student_t_two_sided_known_values(t, df, expected):
    assert student_t_two_sided_p(t, df) == pytest.approx(expected, abs=2e-5)


def test_incomplete_beta_identities():
    assert regularized_incomplete_beta(1, 1, 0.3) == pytest.approx(0.3)            # uniform CDF
    assert regularized_incomplete_beta(2, 3, 0.4) == pytest.approx(1 - regularized_incomplete_beta(3, 2, 0.6))
    assert regularized_incomplete_beta(0.5, 0.5, 0.5) == pytest.approx(0.5)        # symmetric
    assert regularized_incomplete_beta(2, 2, 0) == 0.0 and regularized_incomplete_beta(2, 2, 1) == 1.0


def test_student_t_matches_scipy_when_available():
    stats = pytest.importorskip("scipy.stats")
    for t in (0.1, 0.7, 1.5, 2.6, 4.0, 9.0):
        for df in (1.3, 2.0, 7.5, 30.0, 412.7, 9999.0):
            assert student_t_two_sided_p(t, df) == pytest.approx(2 * stats.t.sf(t, df), rel=1e-9, abs=1e-14)


def test_welch_matches_scipy_when_available():
    stats = pytest.importorskip("scipy.stats")
    got = welch_test(0.05, 1.1, 4000, 0.09, 0.9, 3500)
    ref = stats.ttest_ind_from_stats(0.09, 0.9, 3500, 0.05, 1.1, 4000, equal_var=False)
    assert got["t"] == pytest.approx(ref.statistic, rel=1e-12)
    assert got["p_value"] == pytest.approx(ref.pvalue, rel=1e-9)


def test_welch_edge_cases():
    assert welch_test(0, 1, 1, 0.1, 1, 100)["p_value"] is None          # n < 2
    assert welch_test(0.1, 0, 50, 0.1, 0, 50)["p_value"] == 1.0         # zero variance, equal
    assert welch_test(0.1, 0, 50, 0.2, 0, 50)["p_value"] == 0.0         # zero variance, different
    r = welch_test(0.0, 1.0, 10, 0.0, 1.0, 10)
    assert r["t"] == 0 and r["p_value"] == pytest.approx(1.0)
    assert r["df"] == pytest.approx(18.0)                               # equal n and var → n1+n2-2


# ── verdict ──────────────────────────────────────────────────────────────────

def _m(n, exp, std=1.0, dd=-0.10, sharpe=1.0):
    return {"n_trades": n, "mean_r": exp, "std_r": std, "hit_ratio": 0.5, "expectancy_r": exp,
            "profit_factor": 1.2, "sharpe": sharpe, "max_drawdown": dd, "total_return": 0.3}


def arms(*, n=5000, n_oos=1500, base=0.05, var=0.10, is_delta=None, oos_delta=None, std=1.0,
         var_dd=-0.11, var_sharpe=1.0, var_n=None):
    vn = var_n or n
    is_d = (var - base) if is_delta is None else is_delta
    oos_d = (var - base) if oos_delta is None else oos_delta
    out = {
        "baseline": {"full": _m(n, base, std), "in_sample": _m(n - n_oos, base, std),
                     "out_of_sample": _m(n_oos, base, std)},
        "variant": {"full": _m(vn, var, std, dd=var_dd, sharpe=var_sharpe),
                    "in_sample": _m(vn - min(n_oos, vn), base + is_d, std),
                    "out_of_sample": _m(min(n_oos, vn), base + oos_d, std)},
    }
    return BacktestArms.model_validate(out).model_dump(mode="json")   # contract-valid


def test_improved_when_all_conditions_hold():
    ev = evaluate_arms(arms(), TH)
    assert ev["verdict"] == "IMPROVED", ev
    assert all(ev["checks"].values())
    assert ev["delta_expectancy_r"]["full"] == pytest.approx(0.05)
    assert ev["welch"]["p_value"] < 0.05


def test_exact_threshold_delta_counts_despite_float_rounding():
    # 0.30 - 0.28 = 0.01999999999999999 in binary floating point
    ev = evaluate_arms(arms(n=200_000, n_oos=60_000, base=0.28, var=0.30), TH)
    assert ev["checks"]["delta_full_meets_min"] and ev["verdict"] == "IMPROVED"


def test_worse_when_significantly_negative():
    ev = evaluate_arms(arms(base=0.10, var=0.05), TH)
    assert ev["verdict"] == "WORSE"


def test_worse_does_not_require_min_trades_but_needs_significance():
    ev = evaluate_arms(arms(n=900, n_oos=270, base=0.30, var=0.10, std=0.5), TH)
    assert not ev["checks"]["enough_trades"] and ev["verdict"] == "WORSE"
    ev = evaluate_arms(arms(n=200, n_oos=60, base=0.10, var=0.07), TH)   # -0.03R, not significant
    assert ev["verdict"] == "INCONCLUSIVE"


def test_no_effect_when_small_delta_with_enough_trades():
    ev = evaluate_arms(arms(base=0.05, var=0.06), TH)
    assert ev["verdict"] == "NO_EFFECT"
    # even when statistically significant: below the practical threshold
    ev = evaluate_arms(arms(n=400_000, n_oos=120_000, base=0.05, var=0.065), TH)
    assert ev["checks"]["significant"] and ev["verdict"] == "NO_EFFECT"


def test_too_few_trades_is_inconclusive():
    ev = evaluate_arms(arms(n=999, n_oos=300, base=0.05, var=0.30), TH)
    assert ev["verdict"] == "INCONCLUSIVE" and not ev["checks"]["enough_trades"]
    ev = evaluate_arms(arms(n=5000, n_oos=299), TH)
    assert ev["verdict"] == "INCONCLUSIVE" and not ev["checks"]["enough_oos_trades"]
    ev = evaluate_arms(arms(n=999, n_oos=300, base=0.05, var=0.06), TH)   # small delta, too few → not NO_EFFECT
    assert ev["verdict"] == "INCONCLUSIVE"
    assert any("trades baseline/variant" in r for r in ev["reasons"])


def test_variant_that_cuts_trades_below_min_is_inconclusive():
    ev = evaluate_arms(arms(n=5000, n_oos=1500, var_n=800), TH)
    assert ev["verdict"] == "INCONCLUSIVE"


@pytest.mark.parametrize("is_delta, oos_delta", [(0.05, -0.01), (-0.01, 0.08), (0.05, 0.0)])
def test_oos_or_is_sign_disagreement_blocks_improved(is_delta, oos_delta):
    ev = evaluate_arms(arms(is_delta=is_delta, oos_delta=oos_delta), TH)
    assert ev["verdict"] == "INCONCLUSIVE"
    assert any("sign disagreement" in r for r in ev["reasons"])


def test_drawdown_guard():
    assert evaluate_arms(arms(var_dd=-0.12), TH)["verdict"] == "IMPROVED"          # exactly 2pp worse: ok
    ev = evaluate_arms(arms(var_dd=-0.1201), TH)
    assert ev["verdict"] == "INCONCLUSIVE" and not ev["checks"]["drawdown_ok"]


def test_sharpe_guard():
    assert evaluate_arms(arms(var_sharpe=0.95), TH)["verdict"] == "IMPROVED"       # exactly -0.05: ok
    ev = evaluate_arms(arms(var_sharpe=0.94), TH)
    assert ev["verdict"] == "INCONCLUSIVE" and not ev["checks"]["sharpe_ok"]


def test_not_significant_large_delta_is_inconclusive():
    ev = evaluate_arms(arms(base=0.05, var=0.10, std=3.0), TH)
    assert not ev["checks"]["significant"] and ev["verdict"] == "INCONCLUSIVE"


def test_verdict_uses_given_thresholds():
    strict = {**TH, "min_delta_r": 0.06}
    assert evaluate_arms(arms(), strict)["verdict"] == "NO_EFFECT"


def test_evaluate_is_pure():
    a = arms()
    snapshot = copy.deepcopy(a)
    assert evaluate_arms(a, TH) == evaluate_arms(a, TH)
    assert a == snapshot


def test_contract_rejects_bad_metrics():
    bad = arms()
    bad["variant"]["full"]["expectancy_r"] = math.inf
    with pytest.raises(ValueError):
        BacktestArms.model_validate(bad)
    bad = arms()
    bad["baseline"]["full"]["n_trades"] += 1        # IS + OOS must partition the window
    with pytest.raises(ValueError):
        BacktestArms.model_validate(bad)
    bad = arms()
    bad["baseline"]["full"]["max_drawdown"] = 0.1   # must be a negative fraction
    with pytest.raises(ValueError):
        BacktestArms.model_validate(bad)


# ── evaluation plan ──────────────────────────────────────────────────────────

def _plan(start=date(2016, 1, 4), end=date(2023, 2, 28), years=3, min_rep=250):
    return build_evaluation_plan(catalog_version="cat-v1", data_start=start, data_end=end,
                                 window_years=years, split_fraction=0.7, min_replication_days=min_rep,
                                 thresholds=TH)


def test_plan_primary_is_last_n_years_split_70_30():
    p = _plan()
    w = p["primary"]
    assert w["end"] == date(2023, 2, 28) and w["start"] == date(2020, 3, 2)   # 2020-02-29 is a Saturday
    assert w["in_sample_days"] == int(w["trading_days"] * 0.7)
    assert w["in_sample_end"] < w["out_of_sample_start"]
    assert 740 <= w["trading_days"] <= 760


def test_plan_replication_is_earliest_years_without_overlap():
    p = _plan()
    r = p["replication"]
    assert r["start"] == date(2016, 1, 4) and r["end"] <= date(2019, 1, 3)
    assert r["end"] < p["primary"]["start"]
    assert r["in_sample_end"] < r["out_of_sample_start"]


def test_plan_replication_truncated_or_absent_on_short_data():
    p = _plan(start=date(2019, 1, 2))            # 4 years of data: only ~1 year before the primary window
    assert p["replication"]["end"] < p["primary"]["start"]
    assert p["replication"]["trading_days"] < 300
    p = _plan(start=date(2019, 6, 3))            # ~9 months before → below 250 trading days
    assert p["replication"] is None and "cannot become PROMOTABLE" in p["replication_note"]


def test_plan_none_without_trading_days():
    assert _plan(start=date(2023, 2, 25), end=date(2023, 2, 26)) is None


# ── variant validation ───────────────────────────────────────────────────────

CATALOG = ExperimentCatalog.model_validate({
    "catalog_version": "sha256-cat-0001", "engine": "alt-backend backtest", "base_preset": "production",
    "engine_ref": "abc123", "data_window": {"start": "2016-01-04", "end": "2023-02-28"},
    "params": [
        {"name": "rvol_min", "type": "float", "current": 1.0, "min": 0.5, "max": 5.0},
        {"name": "max_names", "type": "int", "current": 5, "min": 1, "max": 20},
        {"name": "use_vwap", "type": "bool", "current": False},
        {"name": "entry_mode", "type": "enum", "current": "production_confirm_limit",
         "choices": ["production_confirm_limit", "market_on_break"]},
        {"name": "dead_zone", "type": "time_range|null", "current": ["10:00", "10:30"],
         "min": "09:30", "max": "16:00"},
    ],
    "not_backtestable": ["max_names_per_sector"],
}).model_dump(mode="json")


def _v(**overrides):
    return {"base_preset": "production", "catalog_version": None, "overrides": overrides}


def test_valid_variant_normalized_and_version_stamped():
    norm, reasons = validate_variant(_v(rvol_min=2, max_names=7.0, dead_zone=None), CATALOG)
    assert reasons == []
    assert norm == {"base_preset": "production", "catalog_version": "sha256-cat-0001",
                    "overrides": {"dead_zone": None, "max_names": 7, "rvol_min": 2.0}}
    assert isinstance(norm["overrides"]["rvol_min"], float) and isinstance(norm["overrides"]["max_names"], int)


@pytest.mark.parametrize("variant, fragment", [
    (None, "free-text"),
    (_v(), "0 overrides"),
    (_v(rvol_min=2.0, max_names=6, use_vwap=True, entry_mode="market_on_break"), "4 overrides"),
    (_v(nope=1), "not a catalog parameter"),
    (_v(max_names_per_sector=2), "not backtestable"),
    (_v(rvol_min=9.0), "above max"),
    (_v(rvol_min=0.1), "below min"),
    (_v(rvol_min="2"), "finite number"),
    (_v(rvol_min=True), "finite number"),
    (_v(max_names=2.5), "integer"),
    (_v(use_vwap="yes"), "boolean"),
    (_v(entry_mode="limit"), "one of"),
    (_v(dead_zone=["10:30", "10:00"]), "start must be before end"),
    (_v(dead_zone=["9:30", "10:00"]), "HH:MM"),
    (_v(dead_zone=["09:00", "10:00"]), "starts before min"),
    (_v(rvol_min=1.0), "equals the current value"),
    (_v(dead_zone=["10:00", "10:30"]), "equals the current value"),
    ({**_v(rvol_min=2.0), "catalog_version": "old"}, "not the current catalog"),
    ({**_v(rvol_min=2.0), "base_preset": "aggressive"}, "base_preset"),
])
def test_invalid_variants(variant, fragment):
    norm, reasons = validate_variant(variant, CATALOG)
    assert norm is None and any(fragment in r for r in reasons), reasons


def test_no_catalog_is_not_runnable():
    norm, reasons = validate_variant(_v(rvol_min=2.0), None)
    assert norm is None and "no catalog published" in reasons[0]


def test_variant_digest_is_semantic():
    a, _ = validate_variant(_v(rvol_min=2, use_vwap=True), CATALOG)
    b, _ = validate_variant({**_v(use_vwap=True, rvol_min=2.0), "catalog_version": "sha256-cat-0001"}, CATALOG)
    c, _ = validate_variant(_v(rvol_min=2.5, use_vwap=True), CATALOG)
    assert variant_digest(a, CATALOG) == variant_digest(b, CATALOG) != variant_digest(c, CATALOG)
    # wording / caveat / catalog_version changes: same experiment
    reworded = {**CATALOG, "catalog_version": "sha256-cat-0002", "not_backtestable": [],
                "params": [{**p, "description": "new words"} for p in CATALOG["params"]]}
    assert variant_digest(a, reworded) == variant_digest(a, CATALOG)
    # a different baseline, bounds or engine fidelity: a different experiment
    other_base = {**CATALOG, "params": [{**CATALOG["params"][1], "current": 6}, *[
        p for p in CATALOG["params"] if p["name"] != "max_names"]]}
    assert variant_digest(a, other_base) != variant_digest(a, CATALOG)
    wider = {**CATALOG, "params": [{**CATALOG["params"][0], "max": 9.0}, *CATALOG["params"][1:]]}
    assert variant_digest(a, wider) != variant_digest(a, CATALOG)
    matched = {**CATALOG, "fidelity": {"status": "matched", "gaps": []}}
    assert variant_digest(a, matched) != variant_digest(a, CATALOG)       # undeclared = partial


def test_restamp_rules():
    variant, _ = validate_variant(_v(rvol_min=2.0), CATALOG)
    plan = _plan()
    plan_json = {k: ({kk: str(vv) if isinstance(vv, date) else vv for kk, vv in v.items()}
                     if isinstance(v, dict) and k in ("primary", "replication") else v) for k, v in plan.items()}
    reworded = {**CATALOG, "catalog_version": "v2", "fidelity": {"status": "matched", "gaps": []},
                "params": [{**p, "description": "x"} for p in CATALOG["params"]]}
    norm, reasons = restamp_variant(variant, plan_json, CATALOG, reworded)
    assert reasons == [] and norm["catalog_version"] == "v2"
    narrowed = {**reworded, "params": [{**CATALOG["params"][0], "max": 4.0}, *CATALOG["params"][1:]]}
    norm, reasons = restamp_variant(variant, plan_json, CATALOG, narrowed)
    assert norm is None and "type/bounds/choices changed" in reasons[0]
    gone = {**reworded, "params": CATALOG["params"][1:]}
    assert "removed" in restamp_variant(variant, plan_json, CATALOG, gone)[1][0]
    shorter = {**reworded, "data_window": {"start": "2018-01-02", "end": "2023-02-28"}}
    assert "outside the new catalog data_window" in restamp_variant(variant, plan_json, CATALOG, shorter)[1][0]


@pytest.mark.parametrize("param", [
    {"name": "x", "type": "float", "current": 9.0, "min": 0, "max": 5},
    {"name": "x", "type": "enum", "current": "a", "choices": ["b"]},
    {"name": "x", "type": "int", "current": 1.5},
    {"name": "x", "type": "time_range|null", "current": ["11:00", "10:00"]},
    {"name": "x", "type": "bool", "current": 1},
    {"name": "x", "type": "float", "current": 1.0, "choices": ["a"]},
])
def test_catalog_rejects_invalid_params(param):
    body = {**CATALOG, "params": [param]}
    with pytest.raises(ValueError):
        ExperimentCatalog.model_validate(body)
