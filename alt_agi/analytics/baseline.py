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


def _changed(r: Mapping[str, Any]) -> float:
    """Shares a lever / the gate changed: ``_shares_changed``, or qty_with_gate - qty_without_gate."""
    if "_shares_changed" in r:
        return float(r["_shares_changed"])
    with_q, without_q = r.get("qty_with_gate"), r.get("qty_without_gate")
    return float(with_q - without_q) if with_q is not None and without_q is not None else 0.0


def cost_caveat(cost_bps_per_side: float, what: str = "resizing random trades") -> str:
    return (
        f"Effects are net of an assumed round-trip cost ({cost_bps_per_side:g} bps per side of the entry price; "
        f"trades without an entry price stay gross), and HELPS / HURTS must also beat {what} (spec 0021)."
    )


def against_random(verdict_reason: tuple[str, str], rows: Sequence[Mapping[str, Any]], cfg: Any) -> tuple[str, str]:
    """A HELPS / HURTS verdict stands only if the evaluable rows' size changes (``_shares_changed`` at
    ``_net_per_share``) beat the same changes applied to random rows; else NO_DETECTABLE_EFFECT (spec 0021).
    ``cfg`` carries ``baseline_resamples``, ``seed`` and ``alpha``."""
    verdict, reason = verdict_reason
    if verdict not in ("HELPS", "HURTS"):
        return verdict, reason
    rows = [r for r in rows if r.get("evaluable", True)]
    cuts = [(r["_net_per_share"], _changed(r)) for r in rows if _changed(r)]
    b = random_subset_test([r["_net_per_share"] for r in rows], cuts, cfg.baseline_resamples, cfg.seed)
    p = b["p_helps"] if verdict == "HELPS" else b["p_hurts"]
    if p is None or p >= cfg.alpha:
        return "NO_DETECTABLE_EFFECT", f"{reason}; not distinguishable from resizing random trades (p={p})"
    return verdict, f"{reason}; beats resizing random trades (p={p:.4f}, net of costs)"


def complete_session_rows(rows: Sequence[Mapping[str, Any]], sessions: Sequence[Mapping[str, Any]]) -> list:
    """The rows of complete sessions only: the random baseline draws from what the verdict is checked on."""
    complete = {(s["environment"], s["session_date"]) for s in sessions if s["complete"]}
    return [r for r in rows if (r["environment"], r["session_date"]) in complete]
