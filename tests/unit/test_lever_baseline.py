"""Spec 0021: a lever's verdict must beat random cuts, after costs, corrected across levers, stored once."""

from __future__ import annotations

from alt_agi.analytics import lever_value as lv
from alt_agi.analytics.baseline import holm, random_subset_test
from tests.unit.test_lever_value import _chain, _day, _lever, _snap


def _days(winner_cut: bool, n: int = 25, entry: float | None = None):
    to_s, dec_s = [], []
    for i in range(n):
        sd = f"2030-03-{i + 1:02d}"
        cut_w = _chain(40, regime=20) if winner_cut else _chain(40)
        cut_l = _chain(40) if winner_cut else _chain(40, regime=20)
        to, dec = _day(sd, [(f"W{i:03d}", 40.0, 40 if not winner_cut else 20, cut_w),
                            (f"L{i:03d}", -40.0, 40 if winner_cut else 20, cut_l)])
        if entry is not None:
            for t in to["payload"]["closed_trades"]:
                t["avg_entry"] = entry
        to_s.append(to)
        dec_s.append(dec)
    return to_s, dec_s


def test_a_lever_helps_only_against_random_subsets_after_costs():
    # cutting the loser of every session: better than random → HELPS
    v = _lever(lv.evaluate(*_days(winner_cut=False)), "regime_sizing")["value"]
    assert v["verdict"] == "HELPS" and "beats random cuts" in v["reason"]
    # every trade cut alike (no selection): the same as random → never HELPS
    to_s, dec_s = [], []
    for i in range(25):
        to, dec = _day(f"2030-04-{i + 1:02d}", [(f"X{i:03d}", -40.0, 20, _chain(40, regime=20))])
        to_s.append(to)
        dec_s.append(dec)
    v = _lever(lv.evaluate(to_s, dec_s), "regime_sizing")["value"]
    assert v["verdict"] != "HELPS" and "random" in v["reason"]
    # costs are applied: with an entry price, a small gross win becomes a net loss per share
    to, dec = _day("2030-05-01", [("C", 1.0, 100, _chain(100))])
    to["payload"]["closed_trades"][0]["avg_entry"] = 100.0      # 2 x 15 bps of $100 = $0.30 per share
    trades, _ = lv.normalize_trades([to])
    assert float(lv.net_per_share(trades[0], 15.0)) == 0.01 - 0.30
    assert "net of an assumed round-trip cost" in " ".join(lv.evaluate([to], [dec])["caveats"])


def test_several_levers_are_corrected_for_multiple_testing():
    adj = holm({"a": 0.01, "b": 0.02, "c": 0.04, "d": None})
    assert adj == {"a": 0.03, "b": 0.04, "c": 0.04, "d": None}
    # a borderline single-lever p-value no longer passes once three levers are tested
    assert holm({"x": 0.03, "y": 0.5, "z": 0.6})["x"] == 0.09
    r = random_subset_test([1.0, -1.0] * 50, [(-1.0, -10.0)] * 20, resamples=500, seed=1)
    assert r["p_helps"] < 0.01 and r["random_mean"] is not None


def test_verdicts_are_stored_once_not_recomputed_on_read():
    from alt_agi.analytics import value_store

    calls = []
    original = lv.evaluate

    def counting(*a, **k):
        calls.append(1)
        return original(*a, **k)

    store: dict = {}
    to_s, dec_s = _days(winner_cut=False)
    key = value_store.evidence_key("levers", "paper", None, to_s, dec_s, lv.LeverValueConfig())
    first = value_store.stored_or_compute(store, key, lambda: counting(to_s, dec_s))
    second = value_store.stored_or_compute(store, key, lambda: counting(to_s, dec_s))
    assert first == second and len(calls) == 1
    # a new session changes the key: computed once more, never on a plain re-read
    more_to, more_dec = _day("2030-03-30", [("N", 5.0, 10, _chain(10))])
    key2 = value_store.evidence_key("levers", "paper", None, [*to_s, more_to], [*dec_s, more_dec],
                                    lv.LeverValueConfig())
    assert key2 != key
    assert _snap  # fixture import kept for parity with the lever tests


def test_the_gate_baseline_draws_only_from_complete_sessions(monkeypatch):
    from alt_agi.analytics import intel_gate_value as g

    seen: list[list] = []
    monkeypatch.setattr(g, "_gate_verdict", lambda ev, boot, cfg: ("HELPS", "r"))
    monkeypatch.setattr(g, "against_random", lambda vr, pool, cfg: (seen.append(pool), vr)[1])
    rows = [{"environment": "paper", "session_date": d, "symbol": s} for d, s in (("d1", "A"), ("d2", "B"))]
    sessions = [{"environment": "paper", "session_date": "d1", "complete": True},
                {"environment": "paper", "session_date": "d2", "complete": False}]
    ev = g._Evidence(effects=[1.0], sessions=1, gated=1, doubtful=1, nonzero=1)
    g._verdict_block(ev, {}, g.GateValueConfig(), rows, sessions)
    assert [r["symbol"] for r in seen[0]] == ["A"]
