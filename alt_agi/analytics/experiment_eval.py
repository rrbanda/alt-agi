"""Experiment-loop evaluation — deterministic, pure functions (no I/O, no LLM).

* ``student_t_two_sided_p`` — Student-t two-sided tail via the regularized incomplete
  beta I_x(df/2, 1/2), x = df / (df + t²), Lentz continued fraction (Numerical Recipes
  §6.4). No scipy dependency (validated against scipy.stats.t to ~1e-10).
* ``paired_t_test`` — the verdict's significance test (v1.3): a paired t-test on per-day
  differences (variant.sum_r − baseline.sum_r) over every trading day of the full window,
  df = days − 1.
* ``welch_test`` — per-trade Welch t-test from summary statistics; reported for
  information only, never used for the verdict.
* ``evaluate_arms`` — the pre-registered verdict (IMPROVED / WORSE / NO_EFFECT /
  INCONCLUSIVE) from both arms' metrics and daily series, using the thresholds stamped in
  the experiment's evaluation plan.
* ``build_evaluation_plan`` — primary window (last N years of the catalog data window)
  and replication window (earliest N years, not overlapping), each split 70/30 by NYSE
  trading days into in-sample / out-of-sample.
* ``validate_variant`` — variant overrides against the catalog.
* ``variant_digest`` — canonical identity of a variant (dedupe).

Why paired-by-day and not per-trade Welch. Welch assumes two independent samples of
independent trades. Neither holds: (a) both arms trade the same days and largely the same
names, so their outcomes share the day's market move; (b) within one arm, the trades of a
day are correlated with each other (same open, same regime), so the effective sample size
is closer to the number of days than the number of trades. (a) alone would make Welch
conservative, (b) makes it anti-conservative, and with several names per day (b) usually
dominates — per-trade Welch can therefore OVERSTATE significance; it is not a
conservative bound. Pairing by day removes the shared day component and aggregating to
days absorbs the within-day clustering. Residual assumptions, not modelled: daily
differences are treated as independent across days (serial correlation, e.g. regime
persistence, is ignored) and approximately normal (reasonable with hundreds of days).

The paired test measures per-day total R (what the account earns); the effect-size gate
is per-trade expectancy (Δexpectancy_r). IMPROVED needs both to point the same way: a
variant that trades less but better can have Δexpectancy_r > 0 and a negative daily
difference — that is INCONCLUSIVE, not IMPROVED.

Multiple testing. Every experiment is tested at the plan's max_p with no family-wise or
FDR correction. The false-discovery rate across many proposals is mitigated, not
controlled, by (1) the mandatory replication on a non-overlapping earlier window (an
independent second test with the same thresholds and same-sign in-/out-of-sample checks)
before anything is PROMOTABLE, (2) the agent caps (EXPERIMENT_MAX_PER_RUN runnable
proposals per run, EXPERIMENT_MAX_QUEUED in flight) and dedupe of identical variants,
which bound how many tests are run, and (3) a human merging the promotion PR.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, timedelta
from typing import Any

from alt_agi.contracts.experiments import SEGMENTS, time_range_bounds_error, time_range_error
from alt_agi.market_calendar import is_trading_day

_EPS = 1e-12            # float tolerance on threshold comparisons (0.30 - 0.28 != 0.02)
PLAN_CALENDAR = "alt-agi NYSE trading days (alt_agi.market_calendar, algorithmic holidays)"
PLAN_TEST = ("paired two-sided t-test on per-trading-day differences (variant.sum_r - baseline.sum_r) "
             "over every trading day of the full window, df = days - 1; in-sample / out-of-sample sign "
             "checks on the mean daily difference; effect size = per-trade delta expectancy_r; per-trade "
             "Welch reported for information only")
PLAN_VERSION = 2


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


def paired_t_test(diffs: list[float]) -> dict[str, float | None]:
    """Two-sided paired t-test of mean(diffs) == 0. Returns {t, df, p_value}; all None
    with fewer than 2 days. Zero variance: p = 1 when every difference is 0, else 0."""
    n = len(diffs)
    if n < 2:
        return {"t": None, "df": None, "p_value": None}
    mean = math.fsum(diffs) / n
    var = math.fsum((d - mean) ** 2 for d in diffs) / (n - 1)
    df = float(n - 1)
    if var <= 0.0:
        return {"t": None, "df": df, "p_value": 1.0 if abs(mean) <= _EPS else 0.0}
    t = mean / math.sqrt(var / n)
    return {"t": t, "df": df, "p_value": student_t_two_sided_p(t, df)}


def _daily_diffs(arms: dict[str, Any], segment: str) -> list[float]:
    b, v = arms["baseline"][segment]["daily"], arms["variant"][segment]["daily"]
    if [str(x["date"]) for x in b] != [str(x["date"]) for x in v]:
        raise ValueError(f"{segment}: baseline and variant daily dates differ")
    return [float(y["sum_r"]) - float(x["sum_r"]) for x, y in zip(b, v)]


# ── Verdict ──────────────────────────────────────────────────────────────────

def evaluate_arms(arms: dict[str, Any], thresholds: dict[str, Any]) -> dict[str, Any]:
    """Pre-registered verdict for one window. ``arms`` = {baseline|variant: {full|in_sample|
    out_of_sample: metrics incl. ``daily``}} (validated ``BacktestArms`` dump; date lists
    equal across arms); ``thresholds`` from the plan.

    IMPROVED iff all: n_trades >= min_trades per arm (full) and >= min_oos_trades per arm
    (OOS); Δexpectancy_r (per trade, full) >= +min_delta_r; mean daily difference > 0 over
    the full window, in-sample and out-of-sample; paired-by-day p < max_p (full window);
    variant max_drawdown not worse than baseline by more than max_dd_worsening; variant
    sharpe >= baseline sharpe − sharpe_tolerance.
    WORSE iff Δexpectancy_r <= −min_delta_r, mean daily difference < 0, paired p < max_p AND
    the same trade minimums as IMPROVED (min_trades per arm full, min_oos_trades OOS) — a
    handful of trades never yields WORSE (forward: never a revert proposal).
    NO_EFFECT iff |Δexpectancy_r| < min_delta_r with enough trades. Otherwise INCONCLUSIVE
    (including too few trades).
    """
    th = thresholds
    b, v = arms["baseline"], arms["variant"]
    delta = {p: round(v[p]["expectancy_r"] - b[p]["expectancy_r"], 12) for p in SEGMENTS}
    diffs = {seg: _daily_diffs(arms, seg) for seg in SEGMENTS}
    mean_daily = {seg: round(math.fsum(d) / len(d), 12) if d else 0.0 for seg, d in diffs.items()}
    paired = paired_t_test(diffs["full"])
    p = paired["p_value"]
    welch = welch_test(b["full"]["expectancy_r"], b["full"]["std_r"], b["full"]["n_trades"],
                       v["full"]["expectancy_r"], v["full"]["std_r"], v["full"]["n_trades"])
    dd_worsening = round(b["full"]["max_drawdown"] - v["full"]["max_drawdown"], 12)  # > 0 = deeper
    sharpe_delta = round(v["full"]["sharpe"] - b["full"]["sharpe"], 12)
    min_delta = float(th["min_delta_r"])
    significant = p is not None and p < th["max_p"]
    checks = {
        "enough_trades": (b["full"]["n_trades"] >= th["min_trades"]
                          and v["full"]["n_trades"] >= th["min_trades"]),
        "enough_oos_trades": (b["out_of_sample"]["n_trades"] >= th["min_oos_trades"]
                              and v["out_of_sample"]["n_trades"] >= th["min_oos_trades"]),
        "delta_full_meets_min": delta["full"] >= min_delta - _EPS,
        "daily_diff_full_positive": mean_daily["full"] > _EPS,
        "daily_diff_in_sample_positive": mean_daily["in_sample"] > _EPS,
        "daily_diff_oos_positive": mean_daily["out_of_sample"] > _EPS,
        "significant": significant,
        "drawdown_ok": dd_worsening <= th["max_dd_worsening"] + _EPS,
        "sharpe_ok": sharpe_delta >= -th["sharpe_tolerance"] - _EPS,
    }
    reasons: list[str] = []
    if all(checks.values()):
        verdict = "IMPROVED"
        reasons.append("all pre-registered IMPROVED conditions met")
    elif (delta["full"] <= -min_delta + _EPS and significant and mean_daily["full"] < -_EPS
          and checks["enough_trades"] and checks["enough_oos_trades"]):
        verdict = "WORSE"
        reasons.append(f"Δexpectancy_r {delta['full']:+.4f}R <= -{min_delta}R, mean daily difference "
                       f"{mean_daily['full']:+.4f}R with paired p={p:.4g}")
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
            checks["daily_diff_in_sample_positive"] and checks["daily_diff_oos_positive"]):
        reasons.append("in-sample / out-of-sample sign disagreement (mean daily difference)")
    if checks["delta_full_meets_min"] and not checks["daily_diff_full_positive"]:
        reasons.append("per-trade expectancy up but per-day total R not (fewer / different trades)")
    if p is None:
        reasons.append("paired test undefined (fewer than 2 trading days)")
    return {
        "verdict": verdict,
        "reasons": reasons,
        "delta_expectancy_r": delta,
        "paired": {**paired, "days": len(diffs["full"]), "mean_daily_diff": mean_daily},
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
        "plan_version": PLAN_VERSION, "primary_metric": "expectancy_r", "test": PLAN_TEST, "calendar": PLAN_CALENDAR,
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
        if lo is None or hi is None or param.get("max_minutes") is None:   # fail closed
            return value, "the catalog publishes no min/max/max_minutes for this time range"
        bad = time_range_bounds_error(value, lo, hi, param.get("max_minutes"))
        if bad:
            return value, bad
    return value, None


def _equal(param_type: str, a: Any, b: Any) -> bool:
    if param_type in ("float", "int") and _num(a) and _num(b):
        return math.isclose(float(a), float(b), rel_tol=1e-12, abs_tol=1e-12)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return list(a) == list(b)
    return a == b


def changed_params(variant: dict[str, Any] | None) -> dict[str, Any]:
    """The parameters a variant changes: its overrides, or a regime playbook's ``set``."""
    v = variant or {}
    pb = v.get("playbook")
    if isinstance(pb, dict) and isinstance(pb.get("set"), dict):
        return dict(pb["set"])
    return dict(v.get("overrides") or {})


def _validate_playbook(playbook: Any, catalog: dict[str, Any],
                       params: dict[str, dict[str, Any]]) -> tuple[dict[str, Any] | None, list[str]]:
    block = catalog.get("playbook")
    if not isinstance(block, dict):
        return None, ["playbook: this catalog has no regime playbooks (the runner's engine cannot "
                      "evaluate them)"]
    if not isinstance(playbook, dict) or set(playbook) != {"when", "set"}:
        return None, ['playbook must be {"when": <condition>, "set": {parameter: value}}']
    reasons: list[str] = []
    conditions = [c.get("name") for c in block.get("conditions") or []]
    when, values = playbook.get("when"), playbook.get("set")
    if when not in conditions:
        reasons.append(f"playbook.when {when!r} is not a catalog condition {conditions}")
    max_set = int(block.get("max_set") or 3)
    if not isinstance(values, dict) or not 1 <= len(values) <= max_set:
        return None, reasons + [f"playbook.set changes 1–{max_set} parameters"]
    allowed = set(block.get("params") or [])
    not_bt = set(catalog.get("not_backtestable") or [])
    from alt_agi.contracts.experiments import param_fidelity  # noqa: PLC0415
    pf = param_fidelity(catalog)
    out: dict[str, Any] = {}
    for name in sorted(values):
        param = params.get(name)
        if name in not_bt:
            reasons.append(f"playbook.set.{name}: listed as not backtestable")
            continue
        if name not in allowed or param is None:
            reasons.append(f"playbook.set.{name}: not a playbook parameter {sorted(allowed)}")
            continue
        if pf.get(name) is False:
            reasons.append(f"playbook.set.{name}: fidelity_ok is false (an engine-vs-live gap affects it) — "
                           "a playbook could never become promotable")
            continue
        value, err = _coerce(param, values[name])
        if err:
            reasons.append(f"playbook.set.{name}: {err}")
            continue
        if _equal(param["type"], value, param.get("current")):
            reasons.append(f"playbook.set.{name}: equals the current value (no change)")
            continue
        out[name] = value
    return ({"when": when, "set": out} if not reasons else None), reasons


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
    params = {p["name"]: p for p in catalog["params"]}
    if variant.get("playbook") is not None:
        if overrides:
            reasons.append("a playbook variant has empty overrides (the playbook's set is the change)")
        pb, pb_reasons = _validate_playbook(variant.get("playbook"), catalog, params)
        reasons += pb_reasons
        if reasons:
            return None, reasons
        return {"base_preset": catalog["base_preset"], "catalog_version": catalog["catalog_version"],
                "overrides": {}, "playbook": pb}, []
    if not (MIN_OVERRIDES <= len(overrides) <= MAX_OVERRIDES):
        reasons.append(f"{len(overrides)} overrides — a variant changes {MIN_OVERRIDES}–{MAX_OVERRIDES} "
                       "parameters")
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
    params = {p["name"]: p for p in catalog["params"]}
    doc: dict[str, Any] = {
        "base_preset": variant["base_preset"],
        "overrides": variant["overrides"],
        "baseline": {n: p.get("current") for n, p in sorted(params.items())},
        "specs": {n: _spec(params[n]) for n in sorted(changed_params(variant)) if n in params},
        "data_window": catalog.get("data_window"),
        "fidelity": fidelity_token(variant, catalog),
    }
    if variant.get("playbook"):
        doc["playbook"] = variant["playbook"]     # absent for plain variants: old digests stand
    canonical = json.dumps(doc, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def fidelity_token(variant: dict[str, Any], catalog: dict[str, Any]) -> str:
    """"matched" when the catalog's fidelity does not make this variant provisional (v1.6:
    no gap affects "all" and every overridden parameter is fidelity_ok), else "partial".
    Equals the v1.2 catalog-level status for legacy catalogs, so stored digests still dedupe."""
    from alt_agi.contracts.experiments import (  # noqa: PLC0415
        effective_fidelity,
        fidelity_provisional_reasons,
        param_fidelity,
    )
    blocked = fidelity_provisional_reasons(effective_fidelity(catalog), param_fidelity(catalog),
                                           changed_params(variant))
    return "partial" if blocked else "matched"


def _spec(param: dict[str, Any] | None) -> dict[str, Any] | None:
    if param is None:
        return None
    lo, hi = param.get("min"), param.get("max")
    return {"type": param.get("type"),
            "min": float(lo) if _num(lo) else lo, "max": float(hi) if _num(hi) else hi,
            "choices": list(param.get("choices") or []) or None,
            "max_minutes": param.get("max_minutes")}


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
    for name in sorted(changed_params(variant)):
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


def segment_dates(window: dict[str, Any]) -> dict[str, list[str]]:
    """The NYSE trading days (ISO) every ``daily`` series of a phase must cover exactly."""
    def _d(v: Any) -> date:
        return v if isinstance(v, date) else date.fromisoformat(str(v))
    return {
        "in_sample": [d.isoformat() for d in trading_days(_d(window["in_sample_start"]),
                                                          _d(window["in_sample_end"]))],
        "out_of_sample": [d.isoformat() for d in trading_days(_d(window["out_of_sample_start"]),
                                                              _d(window["out_of_sample_end"]))],
    }


def daily_coverage_errors(arms: dict[str, Any], window: dict[str, Any]) -> list[str]:
    """[] when every arm's in-sample / out-of-sample ``daily`` dates equal the plan
    window's trading days (zero-trade days included)."""
    expected = segment_dates(window)
    errors: list[str] = []
    for seg in ("in_sample", "out_of_sample"):
        got = [str(d["date"]) for d in arms["baseline"][seg]["daily"]]
        if got != expected[seg]:
            missing = sorted(set(expected[seg]) - set(got))
            extra = sorted(set(got) - set(expected[seg]))
            errors.append(f"{seg}.daily must list every trading day {expected[seg][0]}..{expected[seg][-1]} "
                          f"({len(expected[seg])} days, got {len(got)}); missing {missing[:5]}"
                          f"{'...' if len(missing) > 5 else ''}, unexpected {extra[:5]}"
                          f"{'...' if len(extra) > 5 else ''}")
    return errors


def daily_digest(arms: dict[str, Any]) -> str:
    """sha256 of both arms' daily series (stored instead of the series themselves)."""
    canonical = {arm: {seg: [[str(d["date"]), float(d["sum_r"]), int(d["n"])] for d in arms[arm][seg]["daily"]]
                       for seg in SEGMENTS} for arm in ("baseline", "variant")}
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def baseline_changes(variant: dict[str, Any], old_catalog: dict[str, Any] | None,
                     new_catalog: dict[str, Any]) -> list[str]:
    """Non-overridden parameters whose ``current`` (the baseline) differs between two
    catalogs (added / removed parameters count as changed). Unknown old catalog → changed."""
    if old_catalog is None:
        return ["previous catalog unknown"]
    overridden = set(changed_params(variant))
    old = {p["name"]: p for p in old_catalog.get("params") or []}
    new = {p["name"]: p for p in new_catalog.get("params") or []}
    changed = []
    for name in sorted((set(old) | set(new)) - overridden):
        if name not in old or name not in new:
            changed.append(name)
        elif not _equal(new[name].get("type", ""), old[name].get("current"), new[name].get("current")):
            changed.append(name)
    return changed
