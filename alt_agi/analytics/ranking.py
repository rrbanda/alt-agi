"""Deterministic candidate ranking — normalization, weighted scoring, feature contributions."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from collections.abc import Sequence


def _d(x: float | int | str | Decimal) -> Decimal:
    return Decimal(str(x))


def min_max_normalize(values: Sequence[float | Decimal], *, invert: bool = False) -> list[Decimal]:
    """Min-max normalize to [0, 1]. Ties → 0.0 (no contribution). Invert for metrics where lower is better."""
    if not values:
        return []
    vals = [_d(v) for v in values]
    mn, mx = min(vals), max(vals)
    if mx == mn:
        return [_d("0.0")] * len(vals)  # no variance → zero contribution, never wastes weight
    normed = [(v - mn) / (mx - mn) for v in vals]
    if invert:
        normed = [_d(1) - n for n in normed]
    return normed


def percentile_normalize(values: Sequence[float | Decimal], *, invert: bool = False) -> list[Decimal]:
    """Rank-percentile normalize to [0, 1] (ties share their average rank).

    Robust to outliers: one extreme value cannot compress every other candidate
    toward 0 the way min-max does. No variance → zero contribution (as min-max).
    """
    if not values:
        return []
    vals = [_d(v) for v in values]
    n = len(vals)
    if n == 1 or min(vals) == max(vals):
        return [_d("0.0")] * n
    order = sorted(range(n), key=lambda i: vals[i])
    ranks = [Decimal(0)] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg = _d(i + j) / 2  # average 0-based rank for the tie group
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    normed = [r / _d(n - 1) for r in ranks]
    if invert:
        normed = [_d(1) - x for x in normed]
    return normed


def weighted_score(features: dict[str, Decimal], weights: dict[str, Decimal]) -> Decimal:
    """Dot product of feature values and weights. Missing features score 0.

    Features must already be normalized to [0, 1].
    Total weight need not sum to 1; score is not rescaled.
    """
    score = Decimal(0)
    for name, weight in weights.items():
        score += features.get(name, Decimal(0)) * weight
    return score


def feature_contributions(features: dict[str, Decimal], weights: dict[str, Decimal]) -> dict[str, float]:
    """Signed contribution of each feature to the total weighted score."""
    return {name: float(features.get(name, Decimal(0)) * weight) for name, weight in weights.items()}


def rank_candidates(
    candidates: list[dict[str, Any]],
    weights: dict[str, Decimal],
    feature_extractors: dict[str, Any],
    normalization: str = "percentile",
) -> list[dict[str, Any]]:
    """Rank candidates deterministically.

    Args:
        candidates: list of candidate dicts with at least 'symbol' and 'baseline_rank'.
        weights: feature_name → weight (Decimal).
        feature_extractors: feature_name → callable(candidate) → float | Decimal.

    Returns list sorted by contextual_rank ascending (1 = best).
    Each entry has: symbol, baseline_rank, contextual_rank, raw_features,
                    normalized_features, feature_contributions, score.
    """
    if not candidates:
        return []

    # Extract raw feature values
    raw: list[dict[str, Decimal]] = []
    for cand in candidates:
        row: dict[str, Decimal] = {}
        for feat, extractor in feature_extractors.items():
            try:
                val = extractor(cand)
                row[feat] = _d(val) if val is not None else Decimal("NaN")
            except Exception:
                row[feat] = Decimal("NaN")
        raw.append(row)

    # Normalize each feature across all candidates
    normed: list[dict[str, Decimal]] = [{} for _ in candidates]
    for feat in feature_extractors:
        vals = [r[feat] for r in raw]
        invert = weights.get(feat, Decimal(0)) < 0
        try:
            nan_mask = [v.is_nan() for v in vals]
            valid_vals = [v for v, nan in zip(vals, nan_mask, strict=False) if not nan]
            if not valid_vals:
                norms = [_d("0.5")] * len(vals)
            else:
                # Normalize only finite values; NaN slots become 0.0 (no contribution)
                normalize = percentile_normalize if normalization == "percentile" else min_max_normalize
                valid_norms = normalize(valid_vals, invert=abs(float(weights.get(feat, 0))) > 0 and invert)
                valid_iter = iter(valid_norms)
                norms = [_d("0.0") if nan else next(valid_iter) for nan in nan_mask]
        except Exception:
            norms = [_d("0.5")] * len(vals)
        for i, n in enumerate(norms):
            normed[i][feat] = n

    # Score and sort; break ties by baseline_rank ascending
    scored = []
    abs_weights = {k: abs(v) for k, v in weights.items()}
    for i, cand in enumerate(candidates):
        score = weighted_score(normed[i], abs_weights)
        scored.append(
            {
                "symbol": cand["symbol"],
                "baseline_rank": cand.get("baseline_rank", i + 1),
                "score": score,
                "raw_features": {k: float(v) for k, v in raw[i].items()},
                "normalized_features": {k: float(v) for k, v in normed[i].items()},
                "feature_contributions": feature_contributions(normed[i], abs_weights),
            }
        )

    # Sort descending score, ties broken by baseline_rank ascending
    scored.sort(key=lambda x: (-float(x["score"]), x["baseline_rank"]))
    for rank_i, item in enumerate(scored, start=1):
        item["contextual_rank"] = rank_i

    return scored
