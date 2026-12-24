"""Spec 0021: a parameter family's replication window is never reused."""

from __future__ import annotations

from datetime import date

from alt_agi.analytics.experiment_eval import build_evaluation_plan, replication_blocks

TH = {"min_trades_per_arm": 30, "max_p": 0.05, "min_delta_expectancy_r": 0.05}


def _plan(used=frozenset()):
    return build_evaluation_plan(catalog_version="cat-v1", data_start=date(2016, 1, 4), data_end=date(2023, 2, 28),
                                 window_years=2, split_fraction=0.7, min_replication_days=250, thresholds=TH,
                                 used_replication_starts=used)


def test_replication_windows_rotate_and_are_never_reused():
    first = _plan()
    r1 = first["replication"]
    assert r1["end"] < first["primary"]["start"]
    second = _plan(frozenset({r1["start"].isoformat()}))
    r2 = second["replication"]
    assert r2["start"] < r1["start"] and r2["end"] < r1["start"]                 # an older, disjoint block
    used = {r1["start"].isoformat(), r2["start"].isoformat()}
    third = _plan(frozenset(used))["replication"]
    assert third is not None and third["start"].isoformat() not in used
    # all blocks used: no holdout left, never a reuse
    all_starts = set()
    plan = _plan()
    while plan["replication"] is not None:
        all_starts.add(plan["replication"]["start"].isoformat())
        plan = _plan(frozenset(all_starts))
    assert "no holdout left" in plan["replication_note"] and "cannot become PROMOTABLE" in plan["replication_note"]
    blocks = replication_blocks(date(2016, 1, 4), first["primary"]["start"], 2)
    assert all(a[0] > b[1] for a, b in zip(blocks, blocks[1:], strict=False))       # disjoint, latest first
