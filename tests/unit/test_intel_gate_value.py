"""Intelligence-gate value check (alt_agi/analytics/intel_gate_value.py) — pure logic."""
from __future__ import annotations

import json
import pathlib
from datetime import date, timedelta

from alt_agi.analytics.intel_gate_value import (
    GateValueConfig, bootstrap_mean_ci, evaluate,
)
from alt_agi.contracts.intel_gate import IntelligenceGateValue

FIXTURE = pathlib.Path(__file__).parents[1] / "fixtures" / "payloads" / "intel_gate_synthetic.json"


def _day(i: int) -> str:
    return (date(2030, 1, 7) + timedelta(days=i)).isoformat()


def _to(sd: str, trades: list[tuple[str, float, int]], env: str = "paper", recorded_at: str = "1") -> dict:
    return {"snapshot_id": f"to-{env}-{sd}-{recorded_at}", "environment": env, "session_date": sd,
            "recorded_at": recorded_at,
            "payload": {"session_date": sd, "closed_trades": [
                {"symbol": s, "gross_pnl": p, "quantity": q} for s, p, q in trades]}}


def _dec(sd: str, decisions: list[dict], env: str = "paper") -> dict:
    return {"snapshot_id": f"dec-{env}-{sd}", "environment": env, "session_date": sd, "recorded_at": "1",
            "payload": {"decisions": decisions}}


def _d(symbol: str, tier: str, baseline: int, shadow: int | None, actual: int) -> dict:
    return {"symbol": symbol, "intelligence_tier": None, "reason_code": tier,
            "consumption_result": f"GATE_{tier.upper()}", "baseline_quantity": baseline,
            "shadow_quantity": shadow, "actual_quantity": actual}


def _sessions(n: int, doubtful_pnl, *, approved_per_session: int = 1) -> tuple[list, list]:
    """n sessions; each with one doubtful trade (qty 100, recorded shadow 50/baseline 100,
    observe-only) whose P&L is doubtful_pnl(i), plus approved trades."""
    tos, decs = [], []
    for i in range(n):
        sd = _day(i)
        trades = [("DBT", doubtful_pnl(i), 100)]
        ds = [_d("DBT", "doubtful", 100, 50, 100)]
        for k in range(approved_per_session):
            trades.append((f"AP{k}", 10.0, 10))
            ds.append(_d(f"AP{k}", "approved", 10, None, 10))
        tos.append(_to(sd, trades))
        decs.append(_dec(sd, ds))
    return tos, decs


def _valid(report: dict) -> dict:
    IntelligenceGateValue.model_validate(report)
    return report


# ── verdicts ─────────────────────────────────────────────────────────────────

def test_gate_helps_when_doubtful_trades_lose():
    tos, decs = _sessions(30, lambda i: -100.0 - (i % 5))
    r = _valid(evaluate(tos, decs, []))
    assert r["verdict"]["verdict"] == "HELPS", r["verdict"]
    assert r["verdict"]["doubtful_trades"] == 30 and r["verdict"]["nonzero_sessions"] == 30
    # observe-only: traded the no-gate size (100); gate would have traded 50 → half the loss
    t = next(x for x in r["trades"] if x["symbol"] == "DBT")
    assert (t["qty_with_gate"], t["qty_without_gate"], t["traded_arm"]) == (50, 100, "without_gate")
    assert t["pnl_with_gate"] == 50.0 * t["pnl_without_gate"] / 100.0
    assert t["gate_effect"] > 0 and t["counterfactual_source"] == "recorded"
    assert r["verdict"]["significance"]["ci_low"] > 0
    assert r["per_tier"]["doubtful"]["n_trades"] == 30 and r["per_tier"]["doubtful"]["win_rate"] == 0.0
    assert r["per_tier"]["approved"]["n_trades"] == 30 and r["per_tier"]["approved"]["win_rate"] == 1.0


def test_gate_hurts_when_doubtful_trades_win():
    tos, decs = _sessions(30, lambda i: 100.0 + i)
    r = _valid(evaluate(tos, decs, []))
    assert r["verdict"]["verdict"] == "HURTS"
    assert r["gate_effect"]["total_gate_effect"] < 0
    assert r["verdict"]["sessions_hurt"] == 30


def test_no_detectable_effect_when_mixed():
    tos, decs = _sessions(30, lambda i: 100.0 if i % 2 else -100.0)
    r = _valid(evaluate(tos, decs, []))
    v = r["verdict"]
    assert v["verdict"] == "NO_DETECTABLE_EFFECT"
    assert v["significance"]["ci_low"] < 0 < v["significance"]["ci_high"]


def test_no_detectable_effect_when_gate_never_changed_a_size():
    tos, decs = [], []
    for i in range(20):
        tos.append(_to(_day(i), [("A", 5.0, 10), ("B", -3.0, 10)]))
        decs.append(_dec(_day(i), [_d("A", "approved", 10, None, 10), _d("B", "approved", 10, None, 10)]))
    r = _valid(evaluate(tos, decs, []))
    # no doubtful trade → nothing to judge: still collecting (not a "no effect" verdict)
    assert r["verdict"]["verdict"] == "COLLECTING" and r["verdict"]["doubtful_trades"] == 0
    assert r["gate_effect"]["n_size_changed_trades"] == 0
    r = _valid(evaluate(tos, decs, [], GateValueConfig(min_doubtful_trades=0, min_nonzero_sessions=0)))
    assert r["verdict"]["verdict"] == "NO_DETECTABLE_EFFECT" and "never changed" in r["verdict"]["reason"]


def test_few_doubtful_trades_cannot_decide_the_verdict():
    """Review finding: 20 sessions where only 4 doubtful trades are non-zero used to give
    HELPS (bootstrap over mostly-zero session means is anti-conservative)."""
    tos, decs = [], []
    for i in range(20):
        trades = [("A", 5.0, 10), ("B", 5.0, 10)]
        ds = [_d("A", "approved", 10, None, 10), _d("B", "approved", 10, None, 10)]
        if i < 4:
            trades.append(("DBT", -100.0, 100))
            ds.append(_d("DBT", "doubtful", 100, 50, 100))
        tos.append(_to(_day(i), trades))
        decs.append(_dec(_day(i), ds))
    r = _valid(evaluate(tos, decs, []))
    assert r["verdict"]["verdict"] == "COLLECTING"
    assert r["verdict"]["doubtful_trades"] == 4 and r["verdict"]["nonzero_sessions"] == 4


def test_applied_sizing_flips_which_arm_was_traded():
    """ALT_AGI_DOUBTFUL_SIZING_ENABLED=true: traded = gated size; no-gate size = qty / g."""
    tos = [_to(_day(0), [("DBT", -50.0, 50)])]
    decs = [_dec(_day(0), [{**_d("DBT", "doubtful", 100, 50, 50), "doubtful_sizing_applied": True}])]
    t = evaluate(tos, decs, [])["trades"][0]
    assert (t["qty_with_gate"], t["qty_without_gate"], t["traded_arm"]) == (50, 100, "with_gate")
    assert t["pnl_without_gate"] == -100.0 and t["gate_effect"] == 50.0


# ── COLLECTING thresholds ────────────────────────────────────────────────────

def test_collecting_below_session_threshold():
    tos, decs = _sessions(19, lambda i: -100.0, approved_per_session=2)   # 57 gated trades
    r = evaluate(tos, decs, [])
    assert r["verdict"]["verdict"] == "COLLECTING"
    assert r["verdict"]["evaluable_sessions"] == 19 and r["verdict"]["gated_trades"] == 57
    # the bootstrap is still reported (preliminary), the verdict is not
    assert r["verdict"]["significance"]["ci_low"] is not None


def test_collecting_below_gated_trade_threshold():
    tos, decs = _sessions(25, lambda i: -100.0, approved_per_session=0)   # 25 gated trades
    r = evaluate(tos, decs, [])
    assert r["verdict"]["verdict"] == "COLLECTING" and r["verdict"]["gated_trades"] == 25
    cfg = GateValueConfig(min_sessions=25, min_gated_trades=25, min_doubtful_trades=25)
    r = evaluate(tos, decs, [], cfg)
    # spec 0021: every trade halved alike (no approved trades to tell apart) is no better than random resizing
    assert r["verdict"]["verdict"] == "NO_DETECTABLE_EFFECT" and "random" in r["verdict"]["reason"]
    assert r["config"]["min_gated_trades"] == 25
    tos, decs = _sessions(25, lambda i: -100.0, approved_per_session=3)   # halves the losers, keeps the winners
    r = evaluate(tos, decs, [], GateValueConfig(min_sessions=25, min_gated_trades=25, min_doubtful_trades=25))
    assert r["verdict"]["verdict"] == "HELPS" and "beats resizing random trades" in r["verdict"]["reason"]


def test_empty_window_is_collecting():
    r = _valid(evaluate([], [], []))
    assert r["verdict"]["verdict"] == "COLLECTING"
    assert r["data_availability"]["trades_total"] == 0
    assert any("DECISION" in m for m in r["missing"])


# ── environment split ────────────────────────────────────────────────────────

def test_by_environment_split_and_trades_not_mixed():
    tos = [_to(_day(0), [("X", 10.0, 10)], env="paper"), _to(_day(0), [("X", -20.0, 10)], env="live")]
    decs = [_dec(_day(0), [_d("X", "approved", 10, None, 10)], env="paper"),
            _dec(_day(0), [_d("X", "doubtful", 10, 5, 10)], env="live")]
    r = _valid(evaluate(tos, decs, [], environment=None))
    assert set(r["by_environment"]) == {"paper", "live"}
    assert r["by_environment"]["paper"]["per_tier"]["approved"]["total_pnl"] == 10.0
    assert r["by_environment"]["live"]["per_tier"]["doubtful"]["total_pnl"] == -20.0
    # a paper decision never labels a live trade
    live = next(t for t in r["trades"] if t["environment"] == "live")
    assert live["tier"] == "doubtful" and live["qty_with_gate"] == 5


# ── missing counterfactual fields ────────────────────────────────────────────

def test_doubtful_without_recorded_shadow_is_not_evaluable():
    tos = [_to(_day(0), [("D", -40.0, 20), ("A", 5.0, 5)])]
    decs = [_dec(_day(0), [_d("D", "doubtful", 20, None, 20), _d("A", "approved", 5, None, 5)])]
    r = _valid(evaluate(tos, decs, []))
    d = next(t for t in r["trades"] if t["symbol"] == "D")
    assert d["counterfactual_source"] == "missing" and d["evaluable"] is False and d["gate_effect"] is None
    assert d["note"]
    assert r["gate_effect"]["counterfactual_sources"] == {"missing": 1}
    assert r["verdict"]["evaluable_sessions"] == 0 and r["sessions"][0]["complete"] is False
    assert any("no knowable counterfactual" in m for m in r["missing"])
    # rule-derived only on request, and flagged
    r2 = evaluate(tos, decs, [], GateValueConfig(allow_rule_derived=True))
    d2 = next(t for t in r2["trades"] if t["symbol"] == "D")
    assert d2["counterfactual_source"] == "rule_derived" and d2["qty_with_gate"] == 10
    assert any("rule_derived" in c for c in r2["caveats"])


def test_tier_from_ranking_when_no_decision_and_unknown_without_either():
    tos = [_to(_day(0), [("A", 5.0, 5), ("Z", 1.0, 1)]), _to(_day(1), [("A", 2.0, 2)])]
    ranks = [{"intelligence_id": "r0", "environment": "paper", "session_date": _day(0), "recorded_at": "1",
              "typed_output": json.dumps({"rankings": [{"symbol": "A", "tier": "approved"}]})}]
    r = _valid(evaluate(tos, [], ranks))
    by = {(t["session_date"], t["symbol"]): t for t in r["trades"]}
    assert by[(_day(0), "A")]["tier"] == "approved" and by[(_day(0), "A")]["tier_source"] == "ranking"
    assert by[(_day(0), "Z")]["tier"] == "unranked"           # ranked session, symbol absent
    assert by[(_day(1), "A")]["tier"] == "unknown" and not by[(_day(1), "A")]["evaluable"]
    assert r["data_availability"]["trades_tier_unknown"] == 1


def test_latest_trade_outcome_per_session_wins_and_window_filters():
    tos = [_to(_day(0), [("A", 1.0, 1)], recorded_at="1"), _to(_day(0), [("A", 9.0, 1)], recorded_at="2"),
           _to(_day(3), [("A", 7.0, 1)])]
    r = evaluate(tos, [], [], start=_day(0), end=_day(1))
    assert [t["gross_pnl"] for t in r["trades"]] == [9.0]


def test_bad_trade_rows_are_reported_not_invented():
    tos = [_to(_day(0), [("A", 1.0, 0)])]
    tos[0]["payload"]["closed_trades"].append({"symbol": "B"})
    r = evaluate(tos, [], [])
    assert r["data_availability"]["trades_total"] == 0
    assert len(r["data_availability"]["skipped_trade_rows"]) == 2


# ── deterministic bootstrap ──────────────────────────────────────────────────

def test_bootstrap_is_deterministic_and_seed_sensitive():
    vals = [1.0, -2.0, 3.5, 0.5, -1.0, 2.0, 4.0, -0.5]
    a = bootstrap_mean_ci(vals, resamples=2000, confidence=0.95, seed=7)
    b = bootstrap_mean_ci(vals, resamples=2000, confidence=0.95, seed=7)
    c = bootstrap_mean_ci(vals, resamples=2000, confidence=0.95, seed=8)
    assert a == b
    assert (a["ci_low"], a["ci_high"]) != (c["ci_low"], c["ci_high"])
    assert a["ci_low"] <= a["mean"] <= a["ci_high"]
    assert bootstrap_mean_ci([], resamples=10, confidence=0.95, seed=1)["mean"] is None
    one = bootstrap_mean_ci([3.0], resamples=10, confidence=0.95, seed=1)
    assert one["mean"] == 3.0 and one["ci_low"] is None


def test_full_report_is_deterministic():
    tos, decs = _sessions(22, lambda i: (-1) ** i * 37.0 - 5)
    assert evaluate(tos, decs, []) == evaluate(tos, decs, [])


# ── production-shaped synthetic session (fixtures/payloads/intel_gate_synthetic.json) ──

def test_synthetic_session_ranking_only_is_collecting():
    fx = json.loads(FIXTURE.read_text())
    # the counterfactual arithmetic is pinned gross (cost_bps_per_side=0); costs are tested separately
    r = _valid(evaluate([fx["trade_outcome"]], [], [fx["candidate_ranking"]], GateValueConfig(cost_bps_per_side=0)))
    assert r["verdict"]["verdict"] == "COLLECTING"
    assert r["data_availability"]["trades_total"] == 4
    assert r["data_availability"]["decision_sessions"] == 0
    assert r["data_availability"]["trades_tier_from_ranking"] == 4
    tiers = {t["symbol"]: t["tier"] for t in r["trades"]}
    assert tiers == {"AAAA": "approved", "BBBB": "doubtful", "CCCC": "doubtful", "DDDD": "doubtful"}
    assert r["per_tier"]["doubtful"]["n_trades"] == 3 and r["per_tier"]["approved"]["n_trades"] == 1
    assert r["per_tier"]["doubtful"]["total_pnl"] == -40.0
    assert r["per_tier"]["approved"]["total_pnl"] == 30.0
    # no recorded counterfactual: doubtful trades are not evaluable unless rule-derived is asked for
    assert r["gate_effect"]["counterfactual_sources"] == {"missing": 3}
    # the session is incomplete (3 doubtful trades lack a counterfactual) → not in the verdict
    assert r["verdict"]["evaluable_sessions"] == 0 and r["verdict"]["gated_trades"] == 0
    assert r["sessions"][0]["complete"] is False and r["gate_effect"]["n_evaluable_trades"] == 1
    est = evaluate([fx["trade_outcome"]], [], [fx["candidate_ranking"]],
                   GateValueConfig(allow_rule_derived=True, cost_bps_per_side=0))
    assert est["verdict"]["verdict"] == "COLLECTING" and est["verdict"]["evaluable_sessions"] == 1
    assert est["gate_effect"]["total_gate_effect"] == 20.0     # +12.5 − 22.5 + 30.0


def test_synthetic_session_with_recorded_decisions():
    """Export shape: intelligence_tier null, tier in reason_code, regime-halved actual."""
    fx = json.loads(FIXTURE.read_text())
    exp = fx["decision_export"]
    dec_row = {"snapshot_id": exp["snapshot_id"], "environment": "paper",
               "session_date": exp["context"]["session_date"], "recorded_at": "1", "payload": exp["payload"]}
    r = _valid(evaluate([fx["trade_outcome"]], [dec_row], [fx["candidate_ranking"]],
                        GateValueConfig(cost_bps_per_side=0)))
    net = _valid(evaluate([fx["trade_outcome"]], [dec_row], [fx["candidate_ranking"]]))
    assert any("net of an assumed round-trip cost" in c for c in net["caveats"])     # spec 0021
    assert r["data_availability"]["trades_tier_from_decision"] == 4
    assert r["data_availability"]["decisions_without_outcome"] == 1          # EEEE never filled
    tiers = {t["symbol"]: t["tier"] for t in r["trades"]}
    assert tiers.pop("DDDD") == "doubtful" and set(tiers.values()) == {"unranked"}   # recorded beats ranking
    d = next(t for t in r["trades"] if t["symbol"] == "DDDD")
    # baseline 801, shadow 400 = floor(801 × 0.5) → g = 0.5; observe-only, traded 400
    assert (d["qty_with_gate"], d["qty_without_gate"], d["traded_arm"]) == (200, 400, "without_gate")
    assert d["counterfactual_source"] == "recorded" and d["gate_effect"] == 30.0
    assert r["sessions"][0]["complete"] is True
    v = r["verdict"]
    assert v["verdict"] == "COLLECTING" and v["evaluable_sessions"] == 1 and v["gated_trades"] == 1
    assert r["gate_effect"]["total_gate_effect"] == 30.0


def test_recorded_factor_falls_back_to_ratio_when_rule_does_not_reproduce_shadow():
    tos = [_to(_day(0), [("D", -30.0, 30)])]
    decs = [_dec(_day(0), [_d("D", "doubtful", 30, 10, 30)])]        # 10/30 ≠ floor(30 × 0.5)
    t = evaluate(tos, decs, [])["trades"][0]
    assert (t["qty_with_gate"], t["qty_without_gate"]) == (10, 30)
