"""Experiment-loop evaluation: Student t / Welch, verdict rules, evaluation plan, variant validation."""
from __future__ import annotations

import copy
import math
from datetime import date

import pytest

from alt_agi.analytics.experiment_eval import (
    baseline_changes,
    build_evaluation_plan,
    daily_coverage_errors,
    evaluate_arms,
    paired_t_test,
    regularized_incomplete_beta,
    restamp_variant,
    student_t_two_sided_p,
    validate_variant,
    variant_digest,
    welch_test,
)
from alt_agi.contracts.experiments import BacktestArms, DailyR, ExperimentCatalog
from tests.fixtures.experiment_arms import arm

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

def _window_dates():
    from alt_agi.analytics.experiment_eval import segment_dates
    plan = build_evaluation_plan(catalog_version="cat-v1", data_start=date(2016, 1, 4), data_end=date(2023, 2, 28),
                                 window_years=3, split_fraction=0.7, min_replication_days=250, thresholds=TH)
    return plan["primary"], segment_dates(plan["primary"])


WINDOW, DATES = _window_dates()


def arms(*, n=5000, n_oos=1500, base=0.05, var=0.10, is_delta=None, oos_delta=None, std=1.0,
         var_dd=-0.11, var_sharpe=1.0, var_n=None):
    vn = var_n or n
    is_d = (var - base) if is_delta is None else is_delta
    oos_d = (var - base) if oos_delta is None else oos_delta
    ins, oos = DATES["in_sample"], DATES["out_of_sample"]
    out = {
        "baseline": arm(ins, oos, n, n_oos, is_exp=base, oos_exp=base, std=std, pattern=0),
        "variant": arm(ins, oos, vn, min(n_oos, vn), is_exp=base + is_d, oos_exp=base + oos_d, std=std,
                       dd=var_dd, sharpe=var_sharpe, pattern=1),
    }
    return BacktestArms.model_validate(out).model_dump(mode="json")   # contract-valid


def test_improved_when_all_conditions_hold():
    ev = evaluate_arms(arms(), TH)
    assert ev["verdict"] == "IMPROVED", ev
    assert all(ev["checks"].values())
    assert ev["delta_expectancy_r"]["full"] == pytest.approx(0.05)
    assert ev["paired"]["p_value"] < 0.05 and ev["paired"]["df"] == ev["paired"]["days"] - 1
    assert ev["paired"]["days"] == WINDOW["trading_days"]
    assert ev["welch"]["p_value"] is not None                     # informational only


def test_exact_threshold_delta_counts_despite_float_rounding():
    # 0.30 - 0.28 = 0.01999999999999999 in binary floating point
    ev = evaluate_arms(arms(n=200_000, n_oos=60_000, base=0.28, var=0.30), TH)
    assert ev["checks"]["delta_full_meets_min"] and ev["verdict"] == "IMPROVED"


def test_worse_when_significantly_negative():
    ev = evaluate_arms(arms(base=0.10, var=0.05), TH)
    assert ev["verdict"] == "WORSE"


def test_worse_requires_min_trades_and_significance():
    # significant and far below -min_delta, but too few trades → never WORSE (v1.7 review fix)
    ev = evaluate_arms(arms(n=900, n_oos=270, base=0.30, var=0.10, std=0.5), TH)
    assert not ev["checks"]["enough_trades"] and ev["checks"]["significant"]
    assert ev["verdict"] == "INCONCLUSIVE"
    ev = evaluate_arms(arms(n=1000, n_oos=200, base=0.30, var=0.10, std=0.5), TH)   # OOS short
    assert ev["checks"]["enough_trades"] and not ev["checks"]["enough_oos_trades"]
    assert ev["verdict"] == "INCONCLUSIVE"
    ev = evaluate_arms(arms(n=1000, n_oos=300, base=0.30, var=0.10, std=0.5), TH)
    assert ev["verdict"] == "WORSE"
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


@pytest.mark.parametrize("is_delta, oos_delta", [(0.05, -0.01), (-0.01, 0.12), (0.05, 0.0)])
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


def test_plan_replication_is_the_latest_unused_block_without_overlap():
    # spec 0021: the block right before the primary window (not always the earliest years)
    p = _plan()
    r = p["replication"]
    assert date(2017, 2, 27) <= r["start"] <= date(2017, 3, 3) and r["end"] < p["primary"]["start"]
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
         "min": "09:30", "max": "16:00", "max_minutes": 90},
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
    (_v(dead_zone=["09:00", "15:59"]), "starts before min"),
    (_v(dead_zone=["10:00", "16:30"]), "ends after max"),
    (_v(dead_zone=["10:00", "13:00"]), "max_minutes 90"),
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
    {"name": "x", "type": "time_range|null", "current": ["11:00", "10:00"], "min": "09:30", "max": "16:00",
     "max_minutes": 60},
    {"name": "x", "type": "time_range|null", "current": ["10:00", "10:30"]},                 # no bounds
    {"name": "x", "type": "time_range|null", "current": ["10:00", "10:30"], "min": "09:30", "max": "16:00"},
    {"name": "x", "type": "time_range|null", "current": ["10:00", "12:00"], "min": "09:30", "max": "16:00",
     "max_minutes": 60},                                                                     # current too long
    {"name": "x", "type": "float", "current": 1.0, "max_minutes": 30},
    {"name": "x", "type": "bool", "current": 1},
    {"name": "x", "type": "float", "current": 1.0, "choices": ["a"]},
])
def test_catalog_rejects_invalid_params(param):
    body = {**CATALOG, "params": [param]}
    with pytest.raises(ValueError):
        ExperimentCatalog.model_validate(body)


# ── v1.3: paired-by-day test, daily validation, baseline changes ──────────────

def test_paired_t_matches_scipy_when_available():
    stats = pytest.importorskip("scipy.stats")
    a = arms()
    b = [d["sum_r"] for d in a["baseline"]["full"]["daily"]]
    v = [d["sum_r"] for d in a["variant"]["full"]["daily"]]
    ref = stats.ttest_rel(v, b)
    got = paired_t_test([y - x for x, y in zip(b, v)])
    assert got["t"] == pytest.approx(ref.statistic, rel=1e-9)
    assert got["p_value"] == pytest.approx(ref.pvalue, rel=1e-8, abs=1e-14)


def test_paired_t_edge_cases():
    assert paired_t_test([0.3])["p_value"] is None
    assert paired_t_test([0.0, 0.0, 0.0])["p_value"] == 1.0
    assert paired_t_test([0.5, 0.5, 0.5])["p_value"] == 0.0
    r = paired_t_test([1.0, -1.0, 1.0, -1.0])
    assert r["t"] == 0 and r["df"] == 3.0 and r["p_value"] == pytest.approx(1.0)


def test_verdict_uses_paired_not_welch():
    """Per-trade Welch can call a difference significant that the per-day pairing does not
    (and vice versa): the verdict follows the paired test only."""
    a = arms(std=3.0)            # noisy days (correlated trades within a day) ...
    for arm_ in a.values():      # ... while per-trade dispersion looks small
        for seg in arm_.values():
            seg["std_r"] = 0.5
    ev = evaluate_arms(BacktestArms.model_validate(a).model_dump(mode="json"), TH)
    assert ev["welch"]["p_value"] < 0.05 and ev["paired"]["p_value"] >= 0.05
    assert ev["verdict"] == "INCONCLUSIVE" and not ev["checks"]["significant"]


def test_expectancy_up_but_daily_total_down_is_not_improved():
    # variant trades far fewer, better trades: Δexpectancy_r > 0, per-day total R lower
    ev = evaluate_arms(arms(n=10000, n_oos=3000, var_n=2000, base=0.05, var=0.10), {**TH, "min_trades": 1000})
    assert ev["checks"]["delta_full_meets_min"] and not ev["checks"]["daily_diff_full_positive"]
    assert ev["verdict"] == "INCONCLUSIVE"
    assert any("per-day total R not" in r for r in ev["reasons"])


def test_daily_contract_validation():
    good = arms()
    bad = copy.deepcopy(good)
    bad["baseline"]["in_sample"]["daily"][3]["n"] += 1                   # n no longer adds up
    with pytest.raises(ValueError, match="n_trades"):
        BacktestArms.model_validate(bad)
    bad = copy.deepcopy(good)
    bad["variant"]["out_of_sample"]["daily"][5]["sum_r"] += 0.01           # sum_r ≠ mean_r × n
    with pytest.raises(ValueError, match="mean_r"):
        BacktestArms.model_validate(bad)
    bad = copy.deepcopy(good)                                             # dates differ across arms
    for seg in ("full", "out_of_sample"):
        bad["variant"][seg]["daily"] = [d for d in bad["variant"][seg]["daily"]
                                        if d["date"] != DATES["out_of_sample"][-1]]
    bad["variant"]["out_of_sample"]["daily"][-1] = {**bad["variant"]["out_of_sample"]["daily"][-1]}
    with pytest.raises(ValueError):
        BacktestArms.model_validate(bad)
    bad = copy.deepcopy(good)
    bad["baseline"]["full"]["daily"] = list(reversed(bad["baseline"]["full"]["daily"]))
    with pytest.raises(ValueError):
        BacktestArms.model_validate(bad)
    bad = copy.deepcopy(good)
    day = bad["baseline"]["in_sample"]["daily"][0]
    with pytest.raises(ValueError, match="n=0"):
        DailyR.model_validate({**day, "n": 0, "sum_r": 0.5})


def test_daily_coverage_against_plan_window():
    a = arms()
    assert daily_coverage_errors(a, WINDOW) == []
    shifted = {**WINDOW, "out_of_sample_end": "2023-03-31"}
    errs = daily_coverage_errors(a, shifted)
    assert errs and "out_of_sample.daily must list every trading day" in errs[0] and "2023-03-01" in errs[0]


def test_baseline_changes():
    variant, _ = validate_variant(_v(rvol_min=2.0), CATALOG)
    assert baseline_changes(variant, CATALOG, CATALOG) == []
    moved = {**CATALOG, "params": [{**p, "current": 7} if p["name"] == "max_names" else p
                                   for p in CATALOG["params"]]}
    assert baseline_changes(variant, CATALOG, moved) == ["max_names"]
    own = {**CATALOG, "params": [{**p, "current": 1.5} if p["name"] == "rvol_min" else p
                                 for p in CATALOG["params"]]}
    assert baseline_changes(variant, CATALOG, own) == []                 # overridden param: not baseline
    assert baseline_changes(variant, None, CATALOG) == ["previous catalog unknown"]


# ── multiple testing: the IMPROVED level is corrected for the trials on the window ──

def test_trial_corrected_max_p():
    from alt_agi.analytics.experiment_eval import trial_corrected_max_p
    assert trial_corrected_max_p(0.05, 1) == 0.05
    assert trial_corrected_max_p(0.05, 5) == pytest.approx(0.01)
    assert trial_corrected_max_p(0.05, 5, "none") == 0.05


def test_a_variant_significant_only_before_correction_is_not_improved():
    plain = evaluate_arms(arms(), TH)
    p = plain["paired"]["p_value"]
    assert plain["verdict"] == "IMPROVED" and p > 0
    corrected = evaluate_arms(arms(), {**TH, "improved_max_p": p / 2, "trials": 20})
    assert corrected["verdict"] == "INCONCLUSIVE" and corrected["checks"]["significant_after_trials"] is False
    assert any("significant_after_trials" in r for r in corrected["reasons"])
    still = evaluate_arms(arms(), {**TH, "improved_max_p": p * 2})
    assert still["verdict"] == "IMPROVED"


def test_detecting_harm_is_not_made_harder_by_the_correction():
    worse = evaluate_arms(arms(base=0.10, var=0.05), {**TH, "improved_max_p": 1e-12, "trials": 10_000})
    assert worse["verdict"] == "WORSE"
