"""Spec 0021: a parameter family's replication window is never reused."""

from __future__ import annotations

from datetime import date

from alt_agi.analytics.experiment_eval import build_evaluation_plan, replication_blocks

TH = {"min_trades_per_arm": 30, "max_p": 0.05, "min_delta_expectancy_r": 0.05}


def _plan(used=(), start=date(2016, 1, 4)):
    return build_evaluation_plan(catalog_version="cat-v1", data_start=start, data_end=date(2023, 2, 28),
                                 window_years=2, split_fraction=0.7, min_replication_days=250, thresholds=TH,
                                 used_replication_windows=tuple(used))


def _w(rep):
    return (rep["start"].isoformat(), rep["end"].isoformat())


def test_replication_windows_rotate_and_are_never_reused():
    first = _plan()
    r1 = first["replication"]
    assert r1["end"] < first["primary"]["start"]
    second = _plan([_w(r1)])
    r2 = second["replication"]
    assert r2["start"] < r1["start"] and r2["end"] < r1["start"]                 # an older, disjoint block
    used = [_w(r1), _w(r2)]
    third = _plan(used)["replication"]
    assert third is not None and _w(third) not in used
    # a shifted data window can't sneak an overlapping block back in
    shifted = _plan([_w(r1)], start=date(2016, 3, 1))["replication"]
    assert shifted is None or shifted["end"] < r1["start"]
    # all blocks used: no holdout left, never a reuse
    spent = []
    plan = _plan()
    while plan["replication"] is not None:
        spent.append(_w(plan["replication"]))
        plan = _plan(spent)
    assert "no holdout left" in plan["replication_note"] and "cannot become PROMOTABLE" in plan["replication_note"]
    blocks = replication_blocks(date(2016, 1, 4), first["primary"]["start"], 2)
    assert all(a[0] > b[1] for a, b in zip(blocks, blocks[1:], strict=False))       # disjoint, latest first


async def test_only_replicated_experiments_of_the_same_family_spend_a_window(monkeypatch):
    from alt_agi.services.experiments import create

    rep = {"start": "2018-03-01", "end": "2020-02-28"}
    exps = [
        {"variant": {"overrides": {"stop_r": 1.2}}, "evaluation_plan": {"replication": rep}, "replication_verdict": "NO_EFFECT"},
        {"variant": {"overrides": {"stop_r": 1.5}}, "evaluation_plan": {"replication": {"start": "2016-01-04", "end": "2018-02-28"}},
         "status": "EVALUATED"},                                              # primary failed: never replicated
        {"variant": {"overrides": {"entry_buffer": 0.1}}, "evaluation_plan": {"replication": rep}, "phase": "replication"},
    ]

    class FakeLoop:
        async def list(self, limit=50, offset=0, statuses=None):
            return exps[offset:offset + limit]

    monkeypatch.setattr(create, "loop", lambda: FakeLoop())
    assert create.parameter_family({"overrides": {"stop_r": 1.0}}) == ("stop_r",)
    assert await create.used_replication_windows(("stop_r",)) == (("2018-03-01", "2020-02-28"),)
    assert await create.used_replication_windows(("entry_buffer",)) == (("2018-03-01", "2020-02-28"),)
