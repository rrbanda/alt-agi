"""Random-subset baselines and multiple-testing correction for lever / gate verdicts (spec 0021).

A lever "helps" only if the trades it cut did worse than the same cuts applied to randomly chosen trades:
``random_subset_test`` keeps the lever's share changes, assigns them to random trades of the same pool
``resamples`` times, and reports one-sided p-values. ``holm`` adjusts several levers' p-values together.
Pure and seeded.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from typing import Any


def random_subset_test(
    pool: Sequence[float], cuts: Sequence[tuple[float, float]], resamples: int = 2000, seed: int = 1729
) -> dict[str, Any]:
    """``pool`` = net P&L per share of every trade; ``cuts`` = (net P&L per share, shares changed) of the trades
    the lever changed. Effect = sum(per_share x shares_changed) (positive = the change saved money)."""
    observed = sum(p * d for p, d in cuts)
    k = len(cuts)
    if k == 0 or len(pool) < k:
        return {"observed": observed, "random_mean": None, "p_helps": None, "p_hurts": None, "resamples": 0}
    rng = random.Random(seed)
    deltas = [d for _, d in cuts]
    above = below = 0
    total = 0.0
    for _ in range(resamples):
        picked = rng.sample(list(pool), k)
        eff = sum(p * d for p, d in zip(picked, deltas, strict=True))
        total += eff
        above += eff >= observed
        below += eff <= observed
    return {
        "observed": observed,
        "random_mean": total / resamples,
        "p_helps": (above + 1) / (resamples + 1),
        "p_hurts": (below + 1) / (resamples + 1),
        "resamples": resamples,
    }


def holm(pvalues: Mapping[str, float | None]) -> dict[str, float | None]:
    """Holm-Bonferroni adjusted p-values (None stays None)."""
    present = sorted(((p, k) for k, p in pvalues.items() if p is not None))
    m = len(present)
    out: dict[str, float | None] = {k: None for k in pvalues}
    running = 0.0
    for i, (p, k) in enumerate(present):
        running = max(running, min(1.0, (m - i) * p))
        out[k] = running
    return out
