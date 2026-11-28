"""Quantitative research utilities — experiment validation, comparison, limitations."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Sequence


def validate_evaluation_period(
    start: date, end: date, min_sessions: int = 20
) -> list[str]:
    """Return list of limitation strings for the evaluation period."""
    issues = []
    if end <= start:
        issues.append("Evaluation period end must be after start.")
    days = (end - start).days
    if days < min_sessions:
        issues.append(
            f"Evaluation period ({days} days) is below minimum ({min_sessions} sessions)."
        )
    return issues


def validate_point_in_time(
    signal_dates: Sequence[date],
    data_available_dates: Sequence[date],
) -> list[str]:
    """Check that each signal_date has available data at or before that date."""
    issues = []
    for sig, avail in zip(signal_dates, data_available_dates):
        if avail > sig:
            issues.append(
                f"Point-in-time violation: signal date {sig} used data available {avail}."
            )
    return issues


def compare_experiments(
    baseline: dict[str, Any],
    variant: dict[str, Any],
    metrics: list[str],
) -> dict[str, Any]:
    """Compute absolute and relative difference for each metric.

    Returns dict: metric → {baseline, variant, absolute_diff, relative_diff, direction}.
    direction: 'IMPROVED' | 'DEGRADED' | 'UNCHANGED' | 'INDETERMINATE'.

    Higher-is-better convention for all listed metrics unless prefixed with 'loss_'.
    """
    comparison: dict[str, Any] = {}
    for m in metrics:
        b_val = baseline.get(m)
        v_val = variant.get(m)
        if b_val is None or v_val is None:
            comparison[m] = {
                "baseline": b_val,
                "variant": v_val,
                "absolute_diff": None,
                "relative_diff": None,
                "direction": "INDETERMINATE",
            }
            continue
        b = Decimal(str(b_val))
        v = Decimal(str(v_val))
        abs_diff = v - b
        rel_diff = abs_diff / b if b != 0 else None
        higher_better = not m.startswith("loss_") and "drawdown" not in m.lower()
        if abs_diff == 0:
            direction = "UNCHANGED"
        elif (higher_better and abs_diff > 0) or (not higher_better and abs_diff < 0):
            direction = "IMPROVED"
        else:
            direction = "DEGRADED"
        comparison[m] = {
            "baseline": float(b),
            "variant": float(v),
            "absolute_diff": float(abs_diff),
            "relative_diff": float(rel_diff) if rel_diff is not None else None,
            "direction": direction,
        }
    return comparison


def assess_limitations(
    *,
    is_bar_modeled: bool = False,
    volume_approximated: bool = False,
    no_intraday_capital_reuse: bool = False,
    sample_size: int | None = None,
    min_sample: int = 30,
    out_of_sample: bool = True,
) -> list[str]:
    """Return documented limitation strings for a research result."""
    lims = []
    if is_bar_modeled:
        lims.append(
            "BAR_MODELED: fills use next-bar open as a conservative proxy. "
            "Actual fills depend on order type, spread, and market conditions."
        )
    if volume_approximated:
        lims.append(
            "VOLUME_APPROXIMATED: opening-range volume estimated as 3% of daily volume "
            "due to absence of intraday bar data for the OR window. "
            "This underestimates liquidity on high-volume mornings."
        )
    if no_intraday_capital_reuse:
        lims.append(
            "NO_INTRADAY_CAPITAL_REUSE: capital released by intraday stops is not "
            "reallocated within the same session. Underestimates opportunity set "
            "relative to a live execution environment."
        )
    if sample_size is not None and sample_size < min_sample:
        lims.append(
            f"SMALL_SAMPLE: {sample_size} sessions is below the {min_sample}-session "
            "minimum for statistical reliability. Results are exploratory."
        )
    if not out_of_sample:
        lims.append(
            "IN_SAMPLE_ONLY: no held-out validation set. Results may overfit "
            "to the specific evaluation period."
        )
    return lims
