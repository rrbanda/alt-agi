"""Per-lever value check (analytics/lever_value) and the gate check's use of lever_effects."""
from __future__ import annotations

from alt_agi.analytics import intel_gate_value as gv
from alt_agi.analytics import lever_value as lv


def _eff(lever_id, before, after, *, mode="active", source="alt-agi", applied=None):
    return {"lever_id": lever_id, "source": source, "mode": mode,
            "applied": (before != after) if applied is None else applied,
            "qty_before": before, "qty_after": after, "factor": None, "detail": None}


def _chain(base, *, doubtful=None, regime=None, pred=None, doubtful_mode="active", tier="approved"):
    """A realistic six-lever chain starting at ``base``; each kwarg is the qty_after of that lever."""
    q = base
    out = []
    d_after = doubtful if doubtful is not None else q
    out.append({**_eff("doubtful_sizing", q, d_after, mode=doubtful_mode), "detail": f"tier={tier}"})
    q = d_after
    out.append(_eff("market_regime_rule", q, q, source="rule"))
    r_after = regime if regime is not None else q
    out.append(_eff("regime_sizing", q, r_after))
    q = r_after
    p_after = pred if pred is not None else q
    out.append(_eff("predicted_return_scaling", q, p_after))
    q = p_after
    out.append(_eff("model_haircut", q, q))
    out.append(_eff("risk_budget_cap", q, q, source="rule"))
    return out


def _snap(kind, sd, payload, env="paper"):
    return {"snapshot_id": f"{kind}-{sd}", "environment": env, "session_date": sd,
            "recorded_at": f"{sd}T21:00:00", "payload": {"session_date": sd, **payload}}


def _day(sd, trades):
    """trades: list of (symbol, gross_pnl, traded_qty, lever_chain|None)."""
    to = _snap("to", sd, {"closed_trades": [{"symbol": s, "gross_pnl": p, "quantity": q}
                                            for s, p, q, _ in trades]})
    dec = _snap("dec", sd, {"decisions": [
        {"symbol": s, "reason_code": "approved", "baseline_quantity": None, "actual_quantity": q,
         **({"lever_effects": ch} if ch is not None else {})} for s, _, q, ch in trades]})
    return to, dec


def _lever(report, lever_id):
    return next(x for x in report["levers"] if x["lever_id"] == lever_id)


def test_regime_lever_effect_on_loser_is_positive():
    # base 50 → regime 37: a $-74 loser on 37 shares is -2/share; without the cut it'd be -100.
    to, dec = _day("2030-01-02", [("AAAA", -74.0, 37, _chain(50, regime=37))])
    r = lv.evaluate([to], [dec])
    reg = _lever(r, "regime_sizing")
    assert reg["n_applied_trades"] == 1 and reg["shares_removed"] == 13
    assert reg["total_effect"] == 26.0
    assert reg["observed_mode"] == "active" and reg["last_seen_session"] == "2030-01-02"
    assert _lever(r, "doubtful_sizing")["total_effect"] == 0.0
    assert reg["value"]["verdict"] == "COLLECTING"


def test_partial_fill_scales_the_step():
    # submitted 40 (after a 50→40 cut), only 20 filled: per-share +1, step -10 × 20/40 = -5.
    to, dec = _day("2030-01-02", [("BBBB", 20.0, 20, _chain(50, pred=40))])
    assert _lever(lv.evaluate([to], [dec]), "predicted_return_scaling")["total_effect"] == -5.0


def test_hurts_verdict_when_lever_consistently_cuts_winners():
    # spec 0021: the lever cuts the winner and leaves the loser of each session — worse than random cuts
    to_s, dec_s = [], []
    for i in range(25):
        sd = f"2030-02-{i + 1:02d}" if i < 28 else None
        to, dec = _day(sd, [(f"W{i:03d}", 40.0, 20, _chain(40 + (i % 3), regime=20)),
                            (f"L{i:03d}", -40.0, 40, _chain(40))])
        to_s.append(to)
        dec_s.append(dec)
    r = lv.evaluate(to_s, dec_s)
    v = _lever(r, "regime_sizing")["value"]
    assert v["verdict"] == "HURTS" and v["evaluable_sessions"] == 25 and v["sessions_hurt"] == 25
    assert "beats random cuts" in v["reason"]


def test_off_lever_is_reported_and_never_credited():
    ch = _chain(40, doubtful_mode="off", tier="doubtful")
    to, dec = _day("2030-01-02", [("CCCC", -40.0, 40, ch)])
    d = _lever(lv.evaluate([to], [dec]), "doubtful_sizing")
    assert d["observed_mode"] == "off" and d["n_applied_trades"] == 0 and d["value"]["evaluable_sessions"] == 0


def test_session_without_lever_effects_is_incomplete_and_reported_missing():
    to, dec = _day("2030-01-02", [("DDDD", 10.0, 10, _chain(20, regime=10)), ("EEEE", 5.0, 5, None)])
    r = lv.evaluate([to], [dec], lv.LeverValueConfig(min_sessions=1, min_applied_trades=1))
    assert r["data_availability"]["complete_sessions"] == 0
    assert _lever(r, "regime_sizing")["value"]["evaluable_sessions"] == 0
    assert any("no lever_effects" in m for m in r["missing"])


def test_catalog_order_skip_lever_and_filter():
    r = lv.evaluate([], [])
    ids = [x["lever_id"] for x in r["levers"]]
    assert ids[:3] == ["doubtful_sizing", "market_regime_rule", "regime_sizing"]
    ex = _lever(r, "eligibility_exclusion")
    assert ex["kind"] == "skip" and ex["value"]["verdict"] == "NOT_MEASURABLE"
    assert all(x["observed_mode"] == "never_seen" for x in r["levers"])
    assert any("lever_effects" in m for m in r["missing"])
    only = lv.evaluate([], [], lever_id="model_haircut")
    assert [x["lever_id"] for x in only["levers"]] == ["model_haircut"]


def test_unknown_lever_id_from_backend_is_surfaced_not_dropped():
    ch = _chain(30) + [_eff("new_backend_lever", 30, 30)]
    to, dec = _day("2030-01-02", [("FFFF", 3.0, 30, ch)])
    new = _lever(lv.evaluate([to], [dec]), "new_backend_lever")
    assert new["source"] == "unknown" and new["n_trades"] == 1


def test_parse_lever_effects_rejects_garbage():
    assert lv.parse_lever_effects(None) is None
    assert lv.parse_lever_effects([]) is None
    assert lv.parse_lever_effects([{"lever_id": "x"}, "junk"]) is None
    assert lv.parse_lever_effects([_eff("x", 2, 1)])[0]["applied"] is True


# ── gate value check reads the doubtful_sizing lever (0079+ records) ─────────

def _gate_day(sd, chain, pnl, qty):
    to = _snap("to", sd, {"closed_trades": [{"symbol": "GGGG", "gross_pnl": pnl, "quantity": qty}]})
    dec = _snap("dec", sd, {"decisions": [{"symbol": "GGGG", "reason_code": "doubtful",
                                           "baseline_quantity": 40, "shadow_quantity": None,
                                           "actual_quantity": qty, "lever_effects": chain}]})
    return to, dec


def test_gate_value_treats_active_doubtful_lever_as_applied():
    # doubtful applied 40 → 20; the trade lost $40 on 20 shares; without the gate 40 shares → -80.
    to, dec = _gate_day("2030-01-02", _chain(40, doubtful=20, tier="doubtful"), -40.0, 20)
    r = gv.evaluate([to], [dec], [])
    t = r["trades"][0]
    assert t["counterfactual_source"] == "recorded" and t["traded_arm"] == "with_gate"
    assert (t["qty_with_gate"], t["qty_without_gate"], t["gate_effect"]) == (20, 40, 40.0)


def test_gate_value_treats_off_doubtful_lever_as_observe_only():
    to, dec = _gate_day("2030-01-02", _chain(40, doubtful_mode="off", tier="doubtful"), -40.0, 40)
    t = gv.evaluate([to], [dec], [], gv.GateValueConfig(doubtful_sizing_applied=True))["trades"][0]
    assert t["traded_arm"] == "without_gate"
    assert (t["qty_with_gate"], t["qty_without_gate"], t["gate_effect"]) == (20, 40, 20.0)
