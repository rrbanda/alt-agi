"""Deterministic runner-result arms with per-day series (contract v1.3) for tests.

Each segment's ``daily`` covers every given date; trades are spread evenly over the days
and each traded day's sum_r is ``expectancy × n_i`` plus a zero-sum noise pattern of scale
``std × sqrt(n_i)`` (different patterns per arm, so per-day differences have variance).
"""
from __future__ import annotations

import math


def _noise(n_days: int, pattern: int) -> list[float]:
    base = [1.0, -1.0] if pattern == 0 else [1.0, 1.0, -1.0, -1.0]
    raw = [base[i % len(base)] for i in range(n_days)]
    mean = sum(raw) / n_days if n_days else 0.0
    return [x - mean for x in raw]


def daily_series(dates: list[str], n: int, exp: float, *, std: float = 1.0, pattern: int = 0) -> list[dict]:
    days = len(dates)
    q, r = divmod(n, days)
    counts = [q + (1 if i < r else 0) for i in range(days)]
    traded = [i for i, c in enumerate(counts) if c]
    noise = _noise(len(traded), pattern)
    sums = [0.0] * days
    for k, i in enumerate(traded):
        sums[i] = exp * counts[i] + noise[k] * std * math.sqrt(counts[i])
    # absorb float drift so the segment adds up to exp × n exactly enough
    if traded:
        drift = math.fsum(sums) - exp * n
        sums[traded[0]] -= drift
    return [{"date": d, "sum_r": s, "n": c} for d, s, c in zip(dates, sums, counts)]


def metrics(dates: list[str], n: int, exp: float, *, std: float = 1.0, dd: float = -0.10,
            sharpe: float = 1.0, pattern: int = 0) -> dict:
    return {"n_trades": n, "mean_r": exp, "std_r": std, "hit_ratio": 0.5, "expectancy_r": exp,
            "profit_factor": 1.2, "sharpe": sharpe, "max_drawdown": dd, "total_return": 0.3,
            "daily": daily_series(dates, n, exp, std=std, pattern=pattern)}


def arm(is_dates: list[str], oos_dates: list[str], n: int, n_oos: int, *, is_exp: float, oos_exp: float,
        std: float = 1.0, dd: float = -0.10, sharpe: float = 1.0, pattern: int = 0) -> dict:
    ins = metrics(is_dates, n - n_oos, is_exp, std=std, dd=dd, sharpe=sharpe, pattern=pattern)
    oos = metrics(oos_dates, n_oos, oos_exp, std=std, dd=dd, sharpe=sharpe, pattern=pattern)
    full_sum = math.fsum(d["sum_r"] for d in ins["daily"] + oos["daily"])
    full_exp = full_sum / n if n else 0.0
    full = {**metrics(is_dates[:1], 0, 0.0, std=std, dd=dd, sharpe=sharpe), "n_trades": n,
            "mean_r": full_exp, "expectancy_r": full_exp, "daily": ins["daily"] + oos["daily"]}
    return {"full": full, "in_sample": ins, "out_of_sample": oos}
