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
  and replication window (the latest unused N-year block before it for the variant's parameter family:
  never reused, spec 0021), each split 70/30 by NYSE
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

Multiple testing. A primary IMPROVED verdict is tested at a trial-corrected level: the plan's
max_p divided by the number of variants evaluated on the same primary window so far
(Bonferroni, ``trial_corrected_max_p``; EXPERIMENT_TRIAL_CORRECTION=none restores the plain
level). Trying many variants on the same history therefore no longer lets a lucky one pass.
WORSE keeps the plan's max_p (detecting harm never gets harder), and the replication on a
non-overlapping earlier window and the forward windows are independent confirmations at the
plan's level. The agent caps and dedupe still bound how many tests run, and a human merges the
promotion PR.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from alt_agi.analytics.experiment_variants import (
    _equal,
    _num,
    changed_params,
    validate_variant,
)
from alt_agi.contracts.experiments import SEGMENTS
from alt_agi.market_calendar import is_trading_day

_EPS = 1e-12  # float tolerance on threshold comparisons (0.30 - 0.28 != 0.02)
PLAN_CALENDAR = "alt-agi NYSE trading days (alt_agi.market_calendar, algorithmic holidays)"
PLAN_TEST = (
    "paired two-sided t-test on per-trading-day differences (variant.sum_r - baseline.sum_r) "
    "over every trading day of the full window, df = days - 1; in-sample / out-of-sample sign "
    "checks on the mean daily difference; effect size = per-trade delta expectancy_r; per-trade "
    "Welch reported for information only"
)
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
    log_bt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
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


def welch_test(mean_a: float, std_a: float, n_a: int, mean_b: float, std_b: float, n_b: int) -> dict[str, float | None]:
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
    return [float(y["sum_r"]) - float(x["sum_r"]) for x, y in zip(b, v, strict=False)]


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
    welch = welch_test(
        b["full"]["expectancy_r"],
        b["full"]["std_r"],
        b["full"]["n_trades"],
        v["full"]["expectancy_r"],
        v["full"]["std_r"],
        v["full"]["n_trades"],
    )
    dd_worsening = round(b["full"]["max_drawdown"] - v["full"]["max_drawdown"], 12)  # > 0 = deeper
    sharpe_delta = round(v["full"]["sharpe"] - b["full"]["sharpe"], 12)
    stats = _WindowStats(delta, mean_daily, paired["p_value"], dd_worsening, sharpe_delta)
    checks = _checks(b, v, th, stats)
    verdict, reasons = _verdict(checks, stats, float(th["min_delta_r"]))
    reasons += _verdict_notes(verdict, checks, stats, _trade_counts(b, v, th))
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


@dataclass(frozen=True)
class _WindowStats:
    delta: dict[str, float]  # Δexpectancy_r per segment
    mean_daily: dict[str, float]  # mean daily difference per segment
    p: float | None  # paired-by-day p value (full window)
    dd_worsening: float
    sharpe_delta: float


def _enough(b: dict[str, Any], v: dict[str, Any], segment: str, minimum: Any) -> bool:
    return b[segment]["n_trades"] >= minimum and v[segment]["n_trades"] >= minimum


def _checks(b: dict[str, Any], v: dict[str, Any], th: dict[str, Any], st: _WindowStats) -> dict[str, bool]:
    min_delta = float(th["min_delta_r"])
    return {
        "enough_trades": _enough(b, v, "full", th["min_trades"]),
        "enough_oos_trades": _enough(b, v, "out_of_sample", th["min_oos_trades"]),
        "delta_full_meets_min": st.delta["full"] >= min_delta - _EPS,
        "daily_diff_full_positive": st.mean_daily["full"] > _EPS,
        "daily_diff_in_sample_positive": st.mean_daily["in_sample"] > _EPS,
        "daily_diff_oos_positive": st.mean_daily["out_of_sample"] > _EPS,
        "significant": st.p is not None and st.p < th["max_p"],
        # IMPROVED only: the plan's level divided by the trials on this window (equal to max_p uncorrected)
        "significant_after_trials": st.p is not None and st.p < th.get("improved_max_p", th["max_p"]),
        "drawdown_ok": st.dd_worsening <= th["max_dd_worsening"] + _EPS,
        "sharpe_ok": st.sharpe_delta >= -th["sharpe_tolerance"] - _EPS,
    }


def _verdict(checks: dict[str, bool], st: _WindowStats, min_delta: float) -> tuple[str, list[str]]:
    enough = checks["enough_trades"] and checks["enough_oos_trades"]
    full = st.delta["full"]
    if all(checks.values()):
        return "IMPROVED", ["all pre-registered IMPROVED conditions met"]
    if full <= -min_delta + _EPS and checks["significant"] and st.mean_daily["full"] < -_EPS and enough:
        return "WORSE", [
            f"Δexpectancy_r {full:+.4f}R <= -{min_delta}R, mean daily difference "
            f"{st.mean_daily['full']:+.4f}R with paired p={st.p:.4g}"
        ]
    if abs(full) < min_delta - _EPS and enough:
        return "NO_EFFECT", [f"|Δexpectancy_r| {abs(full):.4f}R < {min_delta}R with enough trades"]
    failed = [k for k, ok in checks.items() if not ok]
    return "INCONCLUSIVE", [
        "IMPROVED conditions not met: " + ", ".join(failed) if failed else "no verdict condition met"
    ]


def _trade_counts(b: dict[str, Any], v: dict[str, Any], th: dict[str, Any]) -> str:
    return (
        f"trades baseline/variant: full {b['full']['n_trades']}/{v['full']['n_trades']} "
        f"(min {th['min_trades']}), OOS {b['out_of_sample']['n_trades']}/"
        f"{v['out_of_sample']['n_trades']} (min {th['min_oos_trades']})"
    )


def _verdict_notes(verdict: str, checks: dict[str, bool], st: _WindowStats, trade_counts: str) -> list[str]:
    notes: list[str] = []
    if not checks["enough_trades"] or not checks["enough_oos_trades"]:
        notes.append(trade_counts)
    split_disagrees = not (checks["daily_diff_in_sample_positive"] and checks["daily_diff_oos_positive"])
    if verdict != "IMPROVED" and checks["delta_full_meets_min"] and split_disagrees:
        notes.append("in-sample / out-of-sample sign disagreement (mean daily difference)")
    if checks["delta_full_meets_min"] and not checks["daily_diff_full_positive"]:
        notes.append("per-trade expectancy up but per-day total R not (fewer / different trades)")
    if st.p is None:
        notes.append("paired test undefined (fewer than 2 trading days)")
    return notes


def trial_corrected_max_p(max_p: float, trials: int, method: str = "bonferroni") -> float:
    """The significance level an IMPROVED verdict must beat after ``trials`` variants were
    evaluated on the same window (Bonferroni: max_p / trials; ``none``: max_p)."""
    if method == "none" or trials <= 1:
        return max_p
    return max_p / trials


# ── Evaluation plan ──────────────────────────────────────────────────────────


def shift_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # Feb 29 → Feb 28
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
        "start": days[0],
        "end": days[-1],
        "in_sample_start": days[0],
        "in_sample_end": days[k - 1],
        "out_of_sample_start": days[k],
        "out_of_sample_end": days[-1],
        "trading_days": n,
        "in_sample_days": k,
        "out_of_sample_days": n - k,
    }


def build_evaluation_plan(
    *,
    catalog_version: str,
    data_start: date,
    data_end: date,
    window_years: int,
    split_fraction: float,
    min_replication_days: int,
    thresholds: dict[str, Any],
    used_replication_windows: tuple[tuple[str, str], ...] = (),
) -> dict[str, Any] | None:
    """The pre-registered plan, or None when the data window has < 2 trading days. The replication window is
    the latest block before the primary window that overlaps no window this parameter family already spent
    (``used_replication_windows``, ISO (start, end); spec 0021): a holdout is never reused, even if the data
    window moves."""
    primary_days = trading_days(max(data_start, shift_years(data_end, -window_years) + timedelta(days=1)), data_end)
    primary = split_window(primary_days, split_fraction)
    if primary is None:
        return None
    replication, rep_days = None, []
    for block_start, block_end in replication_blocks(data_start, primary["start"], window_years):
        rep_days = trading_days(block_start, block_end)
        if len(rep_days) < min_replication_days:
            break
        candidate = split_window(rep_days, split_fraction)
        if candidate and not _overlaps(candidate, used_replication_windows):
            replication = candidate
            break
    note = (
        None
        if replication
        else (
            f"no unused non-overlapping replication window with >= {min_replication_days} trading days for this "
            "parameter family (no holdout left) — this experiment cannot become PROMOTABLE"
        )
    )
    return {
        "plan_version": PLAN_VERSION,
        "primary_metric": "expectancy_r",
        "test": PLAN_TEST,
        "calendar": PLAN_CALENDAR,
        "catalog_version": catalog_version,
        "data_window": {"start": data_start, "end": data_end},
        "window_years": window_years,
        "split_fraction": split_fraction,
        "primary": primary,
        "replication": replication,
        "replication_note": note,
        "thresholds": dict(thresholds),
    }


def _overlaps(window: dict[str, Any], used: tuple[tuple[str, str], ...]) -> bool:
    start, end = window["start"].isoformat(), window["end"].isoformat()
    return any(not (end < u_start or start > u_end) for u_start, u_end in used)


def replication_blocks(data_start: date, primary_start: date, window_years: int) -> list[tuple[date, date]]:
    """Non-overlapping blocks of ``window_years`` before the primary window, latest first (spec 0021)."""
    out: list[tuple[date, date]] = []
    end = primary_start - timedelta(days=1)
    while end >= data_start:
        start = max(data_start, shift_years(end, -window_years) + timedelta(days=1))
        out.append((start, end))
        end = start - timedelta(days=1)
    return out


# ── Variant validation / identity ────────────────────────────────────────────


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
        doc["playbook"] = variant["playbook"]  # absent for plain variants: old digests stand
    canonical = json.dumps(doc, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def fidelity_token(variant: dict[str, Any], catalog: dict[str, Any]) -> str:
    """ "matched" when the catalog's fidelity does not make this variant provisional (v1.6:
    no gap affects "all" and every overridden parameter is fidelity_ok), else "partial".
    Equals the v1.2 catalog-level status for legacy catalogs, so stored digests still dedupe."""
    from alt_agi.contracts.experiments import (  # noqa: PLC0415
        effective_fidelity,
        fidelity_provisional_reasons,
        param_fidelity,
    )

    blocked = fidelity_provisional_reasons(
        effective_fidelity(catalog), param_fidelity(catalog), changed_params(variant)
    )
    return "partial" if blocked else "matched"


def _spec(param: dict[str, Any] | None) -> dict[str, Any] | None:
    if param is None:
        return None
    lo, hi = param.get("min"), param.get("max")
    return {
        "type": param.get("type"),
        "min": float(lo) if _num(lo) else lo,
        "max": float(hi) if _num(hi) else hi,
        "choices": list(param.get("choices") or []) or None,
        "max_minutes": param.get("max_minutes"),
    }


def _within(window: dict[str, Any] | None, data_window: dict[str, Any]) -> bool:
    if not window:
        return True
    return str(data_window["start"]) <= str(window["start"]) and str(window["end"]) <= str(data_window["end"])


def restamp_variant(
    variant: dict[str, Any],
    plan: dict[str, Any] | None,
    old_catalog: dict[str, Any] | None,
    new_catalog: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[str]]:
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
            reasons.append(f"{name}: type/bounds/choices changed in catalog {new_catalog['catalog_version']!r}")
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
        "in_sample": [d.isoformat() for d in trading_days(_d(window["in_sample_start"]), _d(window["in_sample_end"]))],
        "out_of_sample": [
            d.isoformat() for d in trading_days(_d(window["out_of_sample_start"]), _d(window["out_of_sample_end"]))
        ],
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
            errors.append(
                f"{seg}.daily must list every trading day {expected[seg][0]}..{expected[seg][-1]} "
                f"({len(expected[seg])} days, got {len(got)}); missing {missing[:5]}"
                f"{'...' if len(missing) > 5 else ''}, unexpected {extra[:5]}"
                f"{'...' if len(extra) > 5 else ''}"
            )
    return errors


def daily_digest(arms: dict[str, Any]) -> str:
    """sha256 of both arms' daily series (stored instead of the series themselves)."""
    canonical = {
        arm: {
            seg: [[str(d["date"]), float(d["sum_r"]), int(d["n"])] for d in arms[arm][seg]["daily"]] for seg in SEGMENTS
        }
        for arm in ("baseline", "variant")
    }
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def baseline_changes(
    variant: dict[str, Any], old_catalog: dict[str, Any] | None, new_catalog: dict[str, Any]
) -> list[str]:
    """Non-overridden parameters whose ``current`` (the baseline) differs between two
    catalogs (added / removed parameters count as changed). Unknown old catalog → changed."""
    if old_catalog is None:
        return ["previous catalog unknown"]
    overridden = set(changed_params(variant))
    old = {p["name"]: p for p in old_catalog.get("params") or []}
    new = {p["name"]: p for p in new_catalog.get("params") or []}
    changed = []
    for name in sorted((set(old) | set(new)) - overridden):
        if (
            name not in old
            or name not in new
            or not _equal(new[name].get("type", ""), old[name].get("current"), new[name].get("current"))
        ):
            changed.append(name)
    return changed
