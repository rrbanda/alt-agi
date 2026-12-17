"""Experiment-loop evaluation — deterministic, pure functions (no I/O, no LLM).

* ``student_t_two_sided_p`` / ``welch_test`` — Welch's unequal-variance t-test from
  summary statistics. The Student-t tail is the regularized incomplete beta
  I_x(df/2, 1/2) with x = df / (df + t²), evaluated with the Lentz continued fraction
  (Numerical Recipes §6.4). No scipy dependency.
* ``evaluate_arms`` — the pre-registered verdict (IMPROVED / WORSE / NO_EFFECT /
  INCONCLUSIVE) from baseline and variant metrics, using the thresholds stamped in the
  experiment's evaluation plan.
* ``build_evaluation_plan`` — primary window (last N years of the catalog data window)
  and replication window (earliest N years, not overlapping), each split 70/30 by NYSE
  trading days into in-sample / out-of-sample.
* ``validate_variant`` — variant overrides against the catalog.
* ``variant_digest`` — canonical identity of a variant (dedupe).

Welch's test assumes independent samples; baseline and variant trade the same days and
largely the same names, so their R values are positively correlated and the test is
conservative (it under-states significance), never optimistic.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, timedelta
from typing import Any

from alt_agi.contracts.experiments import time_range_error
from alt_agi.market_calendar import is_trading_day

_EPS = 1e-12            # float tolerance on threshold comparisons (0.30 - 0.28 != 0.02)
PLAN_CALENDAR = "alt-agi NYSE trading days (alt_agi.market_calendar, algorithmic holidays)"
PLAN_TEST = ("Welch two-sided t-test on per-trade R, full window, from summary statistics "
             "(expectancy_r, std_r ddof=1, n_trades)")


# ── Student t / Welch ────────────────────────────────────────────────────────

def _betacf(a: float, b: float, x: float) -> float:
    max_iter, eps, fpmin = 10_000, 3e-16, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    d = fpmin if abs(d) < fpmin else d
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = fpmin if abs(d) < fpmin else d
        c = 1.0 + aa / c
        c = fpmin if abs(c) < fpmin else c
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = fpmin if abs(d) < fpmin else d
        c = 1.0 + aa / c
        c = fpmin if abs(c) < fpmin else c
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            return h
    raise ArithmeticError("incomplete beta continued fraction did not converge")


def regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    """I_x(a, b) for a, b > 0 and 0 <= x <= 1."""
    if a <= 0 or b <= 0:
        raise ValueError("a and b must be > 0")
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_bt = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
              + a * math.log(x) + b * math.log1p(-x))
    bt = math.exp(log_bt)
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def student_t_two_sided_p(t: float, df: float) -> float:
    """P(|T| >= |t|) for Student's t with ``df`` (> 0, may be fractional) degrees of freedom."""
    if df <= 0 or not math.isfinite(df):
        raise ValueError("df must be finite and > 0")
    if not math.isfinite(t):
        return 0.0
    x = df / (df + t * t)
    return min(1.0, max(0.0, regularized_incomplete_beta(df / 2.0, 0.5, x)))


def welch_test(mean_a: float, std_a: float, n_a: int,
               mean_b: float, std_b: float, n_b: int) -> dict[str, float | None]:
    """Welch's t-test of mean_b − mean_a. Returns {t, df, p_value}; all None when either
    sample has fewer than 2 observations. Zero variance in both samples: p = 1 when the
    means are equal, else 0 (the difference is exact)."""
    if n_a < 2 or n_b < 2:
        return {"t": None, "df": None, "p_value": None}
    va, vb = std_a * std_a / n_a, std_b * std_b / n_b
    se2 = va + vb
    diff = mean_b - mean_a
    if se2 <= 0.0:
        return {"t": None, "df": float(n_a + n_b - 2), "p_value": 1.0 if abs(diff) <= _EPS else 0.0}
    t = diff / math.sqrt(se2)
    denom = (va * va / (n_a - 1) if va else 0.0) + (vb * vb / (n_b - 1) if vb else 0.0)
    df = se2 * se2 / denom if denom > 0 else float(n_a + n_b - 2)
    return {"t": t, "df": df, "p_value": student_t_two_sided_p(t, df)}


# ── Verdict ──────────────────────────────────────────────────────────────────

def evaluate_arms(arms: dict[str, Any], thresholds: dict[str, Any]) -> dict[str, Any]:
    """Pre-registered verdict for one window. ``arms`` = {baseline|variant: {full|in_sample|
    out_of_sample: metrics}} (validated ``BacktestArms`` dump); ``thresholds`` from the plan.

    IMPROVED iff all: n_trades >= min_trades per arm (full) and >= min_oos_trades per arm
    (OOS); Δexpectancy_r >= +min_delta_r (full) and > 0 in-sample and > 0 OOS; Welch
    p < max_p (full); variant max_drawdown not worse than baseline by more than
    max_dd_worsening; variant sharpe >= baseline sharpe − sharpe_tolerance.
    WORSE iff Δ <= −min_delta_r and p < max_p. NO_EFFECT iff |Δ| < min_delta_r with
    enough trades. Otherwise INCONCLUSIVE (including too few trades).
    """
    th = thresholds
    b, v = arms["baseline"], arms["variant"]
    delta = {p: round(v[p]["expectancy_r"] - b[p]["expectancy_r"], 12)
             for p in ("full", "in_sample", "out_of_sample")}
    welch = welch_test(b["full"]["expectancy_r"], b["full"]["std_r"], b["full"]["n_trades"],
                       v["full"]["expectancy_r"], v["full"]["std_r"], v["full"]["n_trades"])
    p = welch["p_value"]
    dd_worsening = round(b["full"]["max_drawdown"] - v["full"]["max_drawdown"], 12)  # > 0 = deeper
    sharpe_delta = round(v["full"]["sharpe"] - b["full"]["sharpe"], 12)
    min_delta = float(th["min_delta_r"])
    checks = {
        "enough_trades": (b["full"]["n_trades"] >= th["min_trades"]
                          and v["full"]["n_trades"] >= th["min_trades"]),
        "enough_oos_trades": (b["out_of_sample"]["n_trades"] >= th["min_oos_trades"]
                              and v["out_of_sample"]["n_trades"] >= th["min_oos_trades"]),
        "delta_full_meets_min": delta["full"] >= min_delta - _EPS,
        "delta_in_sample_positive": delta["in_sample"] > _EPS,
        "delta_oos_positive": delta["out_of_sample"] > _EPS,
        "significant": p is not None and p < th["max_p"],
        "drawdown_ok": dd_worsening <= th["max_dd_worsening"] + _EPS,
        "sharpe_ok": sharpe_delta >= -th["sharpe_tolerance"] - _EPS,
    }
    reasons: list[str] = []
    if checks["enough_trades"] and checks["enough_oos_trades"] and all(checks.values()):
        verdict = "IMPROVED"
        reasons.append("all pre-registered IMPROVED conditions met")
    elif delta["full"] <= -min_delta + _EPS and checks["significant"]:
        verdict = "WORSE"
        reasons.append(f"Δexpectancy_r {delta['full']:+.4f}R <= -{min_delta}R with p={p:.4g}")
    elif abs(delta["full"]) < min_delta - _EPS and checks["enough_trades"] and checks["enough_oos_trades"]:
        verdict = "NO_EFFECT"
        reasons.append(f"|Δexpectancy_r| {abs(delta['full']):.4f}R < {min_delta}R with enough trades")
    else:
        verdict = "INCONCLUSIVE"
        failed = [k for k, ok in checks.items() if not ok]
        reasons.append("IMPROVED conditions not met: " + ", ".join(failed) if failed
                       else "no verdict condition met")
    if not checks["enough_trades"] or not checks["enough_oos_trades"]:
        reasons.append(
            f"trades baseline/variant: full {b['full']['n_trades']}/{v['full']['n_trades']} "
            f"(min {th['min_trades']}), OOS {b['out_of_sample']['n_trades']}/"
            f"{v['out_of_sample']['n_trades']} (min {th['min_oos_trades']})")
    if verdict != "IMPROVED" and checks["delta_full_meets_min"] and not (
            checks["delta_in_sample_positive"] and checks["delta_oos_positive"]):
        reasons.append("in-sample / out-of-sample sign disagreement")
    if p is None:
        reasons.append("Welch test undefined (fewer than 2 trades in an arm)")
    return {
        "verdict": verdict,
        "reasons": reasons,
        "delta_expectancy_r": delta,
        "welch": welch,
        "drawdown_worsening": dd_worsening,
        "sharpe_delta": sharpe_delta,
        "checks": checks,
        "thresholds": dict(th),
    }


# ── Evaluation plan ──────────────────────────────────────────────────────────

def shift_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:          # Feb 29 → Feb 28
        return d.replace(year=d.year + years, day=28)


def trading_days(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if is_trading_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def split_window(days: list[date], split_fraction: float) -> dict[str, Any] | None:
    n = len(days)
    if n < 2:
        return None
    k = min(n - 1, max(1, int(n * split_fraction)))
    return {
        "start": days[0], "end": days[-1],
        "in_sample_start": days[0], "in_sample_end": days[k - 1],
        "out_of_sample_start": days[k], "out_of_sample_end": days[-1],
        "trading_days": n, "in_sample_days": k, "out_of_sample_days": n - k,
    }


def build_evaluation_plan(*, catalog_version: str, data_start: date, data_end: date,
                          window_years: int, split_fraction: float, min_replication_days: int,
                          thresholds: dict[str, Any]) -> dict[str, Any] | None:
    """The pre-registered plan, or None when the data window has < 2 trading days."""
    primary_days = trading_days(max(data_start, shift_years(data_end, -window_years) + timedelta(days=1)),
                                data_end)
    primary = split_window(primary_days, split_fraction)
    if primary is None:
        return None
    rep_end = min(shift_years(data_start, window_years) - timedelta(days=1),
                  primary["start"] - timedelta(days=1))
    rep_days = trading_days(data_start, rep_end) if rep_end >= data_start else []
    replication = split_window(rep_days, split_fraction) if len(rep_days) >= min_replication_days else None
    note = None if replication else (
        f"no non-overlapping replication window with >= {min_replication_days} trading days "
        f"({len(rep_days)} available) — this experiment cannot become PROMOTABLE")
    return {
        "plan_version": 1, "primary_metric": "expectancy_r", "test": PLAN_TEST, "calendar": PLAN_CALENDAR,
        "catalog_version": catalog_version,
        "data_window": {"start": data_start, "end": data_end},
        "window_years": window_years, "split_fraction": split_fraction,
        "primary": primary, "replication": replication, "replication_note": note,
        "thresholds": dict(thresholds),
    }


# ── Variant validation / identity ────────────────────────────────────────────

MIN_OVERRIDES, MAX_OVERRIDES = 1, 3


def _num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _coerce(param: dict[str, Any], value: Any) -> tuple[Any, str | None]:
    """(normalized value, error) for one override against its catalog entry."""
    t, lo, hi = param["type"], param.get("min"), param.get("max")
    if t in ("float", "int"):
        if not _num(value):
            return value, f"must be a finite number ({t})"
        if t == "int":
            if not float(value).is_integer():
                return value, "must be an integer"
            value = int(value)
        else:
            value = float(value)
        if lo is not None and value < lo:
            return value, f"below min {lo}"
        if hi is not None and value > hi:
            return value, f"above max {hi}"
        return value, None
    if t == "bool":
        return value, None if isinstance(value, bool) else "must be a boolean"
    if t == "enum":
        return value, None if value in (param.get("choices") or []) else \
            f"must be one of {param.get('choices')}"
    err = time_range_error(value)                       # time_range|null
    if err:
        return value, err
    if value is not None:
        value = [value[0], value[1]]
        if lo is not None and value[0] < lo:
            return value, f"starts before min {lo}"
        if hi is not None and value[1] > hi:
            return value, f"ends after max {hi}"
    return value, None


def _equal(param_type: str, a: Any, b: Any) -> bool:
    if param_type in ("float", "int") and _num(a) and _num(b):
        return math.isclose(float(a), float(b), rel_tol=1e-12, abs_tol=1e-12)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return list(a) == list(b)
    return a == b


def validate_variant(variant: dict[str, Any] | None,
                     catalog: dict[str, Any] | None) -> tuple[dict[str, Any] | None, list[str]]:
    """(normalized variant with the current catalog_version, []) when runnable, else
    (None, reasons). ``catalog`` is the stored ExperimentCatalog dump (or None)."""
    if variant is None:
        return None, ["no variant: a free-text proposal is not backtestable — supply variant.overrides "
                      "(1–3 parameters from get_experiment_catalog)"]
    if catalog is None:
        return None, ["no catalog published — the backtest runner has not published its parameter "
                      "catalog yet, so no variant is runnable"]
    reasons: list[str] = []
    if variant.get("base_preset") != catalog["base_preset"]:
        reasons.append(f"base_preset {variant.get('base_preset')!r} is not the catalog's "
                       f"{catalog['base_preset']!r}")
    given_version = variant.get("catalog_version")
    if given_version not in (None, catalog["catalog_version"]):
        reasons.append(f"catalog_version {given_version!r} is not the current catalog "
                       f"{catalog['catalog_version']!r} — re-read get_experiment_catalog")
    overrides = variant.get("overrides") or {}
    if not (MIN_OVERRIDES <= len(overrides) <= MAX_OVERRIDES):
        reasons.append(f"{len(overrides)} overrides — a variant changes {MIN_OVERRIDES}–{MAX_OVERRIDES} "
                       "parameters")
    params = {p["name"]: p for p in catalog["params"]}
    not_bt = set(catalog.get("not_backtestable") or [])
    normalized: dict[str, Any] = {}
    for name in sorted(overrides):
        value = overrides[name]
        param = params.get(name)
        if param is None:
            reasons.append(f"{name}: listed as not backtestable" if name in not_bt
                           else f"{name}: not a catalog parameter")
            continue
        value, err = _coerce(param, value)
        if err:
            reasons.append(f"{name}: {err}")
            continue
        if _equal(param["type"], value, param.get("current")):
            reasons.append(f"{name}: equals the current value (no change)")
            continue
        normalized[name] = value
    if reasons:
        return None, reasons
    return {"base_preset": catalog["base_preset"], "catalog_version": catalog["catalog_version"],
            "overrides": normalized}, []


def variant_digest(variant: dict[str, Any], catalog: dict[str, Any]) -> str:
    """Semantic identity of an experiment (dedupe): base preset, sorted normalized overrides,
    the baseline (every parameter's current value), the overridden parameters' type /
    bounds / choices, the data window and the engine fidelity status.

    Deliberately NOT the runner's ``catalog_version`` alone: that hash also changes with
    wording (descriptions, caveats), which must not let an agent repeat a variant. A real
    change of baseline, bounds, data window or engine fidelity makes it a new experiment.
    """
    from alt_agi.contracts.experiments import effective_fidelity  # noqa: PLC0415
    params = {p["name"]: p for p in catalog["params"]}
    canonical = json.dumps({
        "base_preset": variant["base_preset"],
        "overrides": variant["overrides"],
        "baseline": {n: p.get("current") for n, p in sorted(params.items())},
        "specs": {n: _spec(params[n]) for n in sorted(variant["overrides"]) if n in params},
        "data_window": catalog.get("data_window"),
        "fidelity": effective_fidelity(catalog)["status"],
    }, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _spec(param: dict[str, Any] | None) -> dict[str, Any] | None:
    if param is None:
        return None
    lo, hi = param.get("min"), param.get("max")
    return {"type": param.get("type"),
            "min": float(lo) if _num(lo) else lo, "max": float(hi) if _num(hi) else hi,
            "choices": list(param.get("choices") or []) or None}


def _within(window: dict[str, Any] | None, data_window: dict[str, Any]) -> bool:
    if not window:
        return True
    return str(data_window["start"]) <= str(window["start"]) and str(window["end"]) <= str(data_window["end"])


def restamp_variant(variant: dict[str, Any], plan: dict[str, Any] | None, old_catalog: dict[str, Any] | None,
                    new_catalog: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """A QUEUED variant after the runner published a new catalog_version.

    Still runnable (→ re-stamped with the new version) unless an overridden parameter
    disappeared or changed its type, bounds or choices, its new ``current`` equals the
    override (the variant would equal the baseline), or the stamped windows fall outside
    the new data window. Description, caveat (not_backtestable) and fidelity changes never
    invalidate queued work.
    """
    reasons: list[str] = []
    old_params = {p["name"]: p for p in (old_catalog or {}).get("params") or []}
    new_params = {p["name"]: p for p in new_catalog["params"]}
    for name in sorted(variant.get("overrides") or {}):
        if name not in new_params:
            reasons.append(f"{name}: removed from the catalog")
        elif old_catalog is not None and _spec(old_params.get(name)) != _spec(new_params[name]):
            reasons.append(f"{name}: type/bounds/choices changed in catalog "
                           f"{new_catalog['catalog_version']!r}")
    if not reasons:
        normalized, errs = validate_variant({**variant, "catalog_version": None}, new_catalog)
        if normalized is None:
            return None, errs
        for phase in ("primary", "replication"):
            if not _within((plan or {}).get(phase), new_catalog["data_window"]):
                return None, [f"the stamped {phase} window is outside the new catalog data_window"]
        return normalized, []
    return None, reasons
