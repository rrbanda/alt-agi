"""Proof card (alt_agi.analytics.proof_card): readiness rules, digest stability and the
markdown neutralisation — pure functions over stored-row shaped dicts."""
from __future__ import annotations

import json

import pytest

from alt_agi.analytics.proof_card import (
    BLOCKER_TEXT,
    build_card,
    card_digest,
    compute_readiness,
    fenced,
    render_markdown,
)
from alt_agi.contracts.proof_card import ExperimentProofCard

ENGINE = "0123456789abcdef0123456789abcdef01234567"
ENGINE_DIGEST = "e" * 64
BASELINE = "b" * 64
THRESHOLDS = {"min_trades": 1000, "min_oos_trades": 300, "min_delta_r": 0.02, "max_p": 0.05,
              "max_dd_worsening": 0.02, "sharpe_tolerance": 0.05}
WINDOW = {"start": "2020-03-02", "end": "2023-02-28", "in_sample_start": "2020-03-02",
          "in_sample_end": "2022-03-01", "out_of_sample_start": "2022-03-02", "out_of_sample_end": "2023-02-28",
          "trading_days": 753, "in_sample_days": 504, "out_of_sample_days": 249}
REP_WINDOW = {**WINDOW, "start": "2017-01-03", "end": "2020-02-28", "in_sample_start": "2017-01-03",
              "in_sample_end": "2019-03-01", "out_of_sample_start": "2019-03-04", "out_of_sample_end": "2020-02-28"}
CATALOG = {"catalog_version": "sha256-cat-0001", "base_preset": "production",
           "params": [{"name": "rvol_min", "type": "float", "current": 1.0, "min": 0.5, "max": 5.0,
                       "description": "minimum relative volume"},
                      {"name": "entry_mode", "type": "enum", "current": "a", "choices": ["a", "b"]}],
           "fidelity": {"status": "matched", "gaps": []}}
CORNERS = ("amb=conservative|fill=through", "amb=optimistic|fill=touch")


def _arms(n=5000, n_oos=1500):
    seg = lambda k, e: {"n_trades": k, "mean_r": e, "std_r": 1.0, "hit_ratio": 0.5, "expectancy_r": e,  # noqa: E731
                        "profit_factor": 1.1, "sharpe": 1.0, "max_drawdown": -0.1, "total_return": 0.2}
    arm = lambda e: {"full": seg(n, e), "in_sample": seg(n - n_oos, e), "out_of_sample": seg(n_oos, e)}  # noqa: E731
    return {"baseline": arm(0.05), "variant": arm(0.10)}


def _eval(verdict, enough=True):
    return {"verdict": verdict, "reasons": [f"{verdict} reason"],
            "delta_expectancy_r": {"full": 0.05, "in_sample": 0.05, "out_of_sample": 0.05},
            "paired": {"t": 3.0, "df": 752, "p_value": 0.001, "days": 753,
                       "mean_daily_diff": {"full": 0.1, "in_sample": 0.1, "out_of_sample": 0.1}},
            "welch": {"t": 1, "df": 1, "p_value": 0.1}, "drawdown_worsening": 0.0, "sharpe_delta": 0.1,
            "checks": {"enough_trades": enough, "enough_oos_trades": enough, "significant": True},
            "thresholds": THRESHOLDS}


def _result(phase, verdicts=None, *, provisional=False, reasons=(), enough=True, engine_ref=ENGINE,
            engine_digest=ENGINE_DIGEST, baseline=BASELINE, exp_id="e-1", forward=None):
    verdicts = {c: "IMPROVED" for c in CORNERS} if verdicts is None else verdicts
    combined = (next(iter(set(verdicts.values()))) if len(set(verdicts.values())) == 1 else "INCONCLUSIVE") \
        if verdicts else "IMPROVED"
    evaluation = {**_eval(combined, enough), "mode_verdicts": verdicts or None,
                  "corner_sensitivity": "fidelity-bracket-sensitive" if len(set(verdicts.values())) > 1 else None}
    if forward:
        evaluation["forward"] = forward
    rid = f"{exp_id}-{phase}" if phase != "forward" else f"{exp_id}-forward-2027-03-01"
    return {"result_id": rid, "experiment_id": exp_id, "source_type": "HISTORICAL_REPLAY", "phase": phase,
            "window": WINDOW if phase != "replication" else REP_WINDOW, "evaluation": evaluation,
            "arms": _arms(), "mode_arms": {c: _arms() for c in verdicts} if verdicts else None,
            "mode_evaluations": {c: _eval(v, enough) for c, v in verdicts.items()} if verdicts else None,
            "mode_verdicts": verdicts or None, "engine_ref": engine_ref, "engine_digest": engine_digest,
            "baseline_digest": baseline, "catalog_version": "sha256-cat-0001", "label": "BAR_MODELED",
            "provisional": provisional, "provisional_reasons": list(reasons), "acceptance_met": not provisional,
            "claim_id": "clm_secret", "notes": ["runner note"], "recorded_at": "2026-12-17T00:00:00+00:00"}


def _exp(status="PROMOTABLE", *, primary=True, replication=True, provisional=False, gaps=None, plan_over=None,
         run_id="agr_0123456789abcdef", **over):
    plan = {"plan_version": 1, "primary_metric": "expectancy_r", "test": "paired-t", "calendar": "NYSE",
            "catalog_version": "sha256-cat-0001", "data_window": {"start": "2016-01-04", "end": "2023-02-28"},
            "window_years": 3, "split_fraction": 0.7, "primary": WINDOW, "replication": REP_WINDOW,
            "thresholds": THRESHOLDS, "fidelity": {"status": "matched", "gaps": []},
            "param_fidelity": {"rvol_min": True}, "required_corners": list(CORNERS),
            "primary_engine_ref": ENGINE, "primary_engine_digest": ENGINE_DIGEST, "baseline_digest": BASELINE,
            **(plan_over or {})}
    exp = {"experiment_id": "e-1", "hypothesis": "Higher RVOL floor improves expectancy", "spec": {},
           "created_at": "2026-12-16T21:00:00+00:00", "recorded_at": "2026-12-16T21:00:01+00:00",
           "status": status, "phase": "replication", "status_reasons": [], "attempts": 0,
           "variant": {"base_preset": "production", "catalog_version": "sha256-cat-0001",
                       "overrides": {"rvol_min": 1.5}},
           "variant_digest": "vd-1", "catalog_version": "sha256-cat-0001", "evaluation_plan": plan,
           "created_by": "hermes", "producer_run_id": run_id,
           "primary_result_id": "e-1-primary" if primary else None,
           "replication_result_id": "e-1-replication" if replication else None,
           "verdict": "IMPROVED" if primary else None, "provisional": provisional, "provisional_gaps": gaps,
           "pr_url": None, "forward_state": None}
    exp.update(over)
    return exp


def _card(exp=None, results=None, catalog=CATALOG, run=None):
    exp = exp or _exp()
    if results is None:
        results = {"e-1-primary": _result("primary"), "e-1-replication": _result("replication")}
    return build_card(exp, results, catalog, run if run is not None else {"skill": "strategy-optimization"},
                      caveats=["BAR_MODELED caveat"], generated_at="2026-12-17T12:00:00+00:00")


def _codes(card):
    return [b["code"] for b in card["readiness"]["blockers"]]


# ── readiness ────────────────────────────────────────────────────────────────

def test_promotable_when_every_rule_holds():
    card = _card()
    assert card["readiness"]["promotable"] is True and card["readiness"]["blockers"] == []
    assert card["readiness"]["state"] == "PROMOTABLE"
    assert all(p["corners_agree"] for p in card["phases"])
    ExperimentProofCard.model_validate(card)


def test_corner_disagreement_blocks():
    prim = _result("primary", {CORNERS[0]: "IMPROVED", CORNERS[1]: "NO_EFFECT"})
    card = _card(_exp("EVALUATED", replication=False), {"e-1-primary": prim})
    assert card["phases"][0]["corners_agree"] is False and card["phases"][0]["verdict"] == "INCONCLUSIVE"
    assert {"CORNER_DISAGREEMENT", "PRIMARY_NOT_IMPROVED"} <= set(_codes(card))
    detail = next(b["detail"] for b in card["readiness"]["blockers"] if b["code"] == "CORNER_DISAGREEMENT")
    assert "IMPROVED" in detail and "NO_EFFECT" in detail
    assert not card["readiness"]["promotable"]


def test_no_corners_blocks():
    prim = _result("primary", {}, provisional=True, reasons=["ambiguity robustness unavailable"])
    card = _card(_exp("EVALUATED", replication=False, provisional=True,
                      gaps=["ambiguity robustness unavailable"]), {"e-1-primary": prim})
    assert card["phases"][0]["corners_agree"] is None and card["phases"][0]["corners"][0]["name"] == "single"
    assert {"NO_CORNERS", "PROVISIONAL", "MISSING_REPLICATION"} <= set(_codes(card))


def test_provisional_and_fidelity_gap_block():
    gap = {"status": "partial", "gaps": [{"id": "g1", "description": "confirm-limit not modelled",
                                          "affects": ["rvol_min"]}]}
    prim = _result("primary", provisional=True, reasons=["rvol_min: fidelity_ok=false (confirm-limit not modelled)"])
    card = _card(_exp("EVALUATED", replication=False, provisional=True,
                      gaps=["rvol_min: fidelity_ok=false (confirm-limit not modelled)"],
                      plan_over={"fidelity": gap, "param_fidelity": {"rvol_min": False}}), {"e-1-primary": prim})
    codes = _codes(card)
    assert "PROVISIONAL" in codes and "FIDELITY_GAP" in codes
    param = card["change"]["parameters"][0]
    assert param["fidelity_ok"] is False and [g["id"] for g in param["blocking_gaps"]] == ["g1"]
    assert card["evidence_quality"]["fidelity_blocking"] == ["rvol_min: fidelity_ok=false (confirm-limit not modelled)"]


def test_lifecycle_provisional_without_result_flag_still_blocks():
    card = _card(_exp("EVALUATED", replication=False, provisional=True, gaps=["engine_digest missing"]),
                 {"e-1-primary": _result("primary")})
    assert "PROVISIONAL" in _codes(card)


def test_missing_replication_window_and_pending_and_missing_result():
    card = _card(_exp("NOT_REPLICATED", replication=False,
                      plan_over={"replication": None, "replication_note": "data window too short"},
                      status_reasons=["data window too short"]), {"e-1-primary": _result("primary")})
    rep = [b for b in card["readiness"]["blockers"] if b["code"] == "MISSING_REPLICATION"]
    assert rep and rep[0]["detail"] == "data window too short" and "NOT_REPLICATED" not in _codes(card)
    card = _card(_exp("QUEUED", replication=False), {"e-1-primary": _result("primary")})
    assert _codes(card) == ["PENDING_REPLICATION"] and card["readiness"]["state"] == "PENDING"
    card = _card(_exp("EVALUATED", replication=False), {"e-1-primary": _result("primary")})
    assert "MISSING_REPLICATION" in _codes(card)


def test_not_replicated_and_not_comparable():
    rep = _result("replication", {c: "NO_EFFECT" for c in CORNERS})
    card = _card(_exp("NOT_REPLICATED"), {"e-1-primary": _result("primary"), "e-1-replication": rep})
    assert "NOT_REPLICATED" in _codes(card)
    rep = _result("replication", engine_digest="f" * 64, baseline="c" * 64)
    card = _card(_exp("NOT_REPLICATED"), {"e-1-primary": _result("primary"), "e-1-replication": rep})
    blk = next(b for b in card["readiness"]["blockers"] if b["code"] == "REPLICATION_NOT_COMPARABLE")
    assert "engine_digest" in blk["detail"] and "baseline_digest" in blk["detail"]


def test_insufficient_trades_and_engine_provenance():
    prim = _result("primary", {c: "INCONCLUSIVE" for c in CORNERS}, enough=False, engine_ref="abc-dirty",
                   engine_digest=None)
    card = _card(_exp("EVALUATED", replication=False), {"e-1-primary": prim})
    assert {"INSUFFICIENT_TRADES", "ENGINE_PROVENANCE", "PRIMARY_NOT_IMPROVED"} <= set(_codes(card))


def test_pending_primary_not_runnable_failed_rejected():
    assert _codes(_card(_exp("QUEUED", primary=False, replication=False), {})) == ["PENDING_PRIMARY"]
    nr = _card(_exp("NOT_RUNNABLE", primary=False, replication=False, variant_digest=None, evaluation_plan=None,
                    status_reasons=["@evil<!-- unknown parameter"]), {})
    assert _codes(nr) == ["NOT_RUNNABLE"] and nr["change"]["runnable"] is False
    assert "FAILED" in _codes(_card(_exp("FAILED", primary=False, replication=False), {}))
    rej = _card(_exp("REJECTED", decision_reference="PR closed: https://github.com/o/r/pull/1",
                     pr_url="https://github.com/o/r/pull/1"))
    assert _codes(rej) == ["REJECTED"] and rej["promotion"]["pr_state"] == "closed"


def test_post_promotion_states():
    fwd_ok = _result("forward", forward={"days": 70, "min_days": 60, "actionable": True,
                                         "transition": "FORWARD_CONFIRMED", "reason": "IMPROVED at every corner"})
    fs = {"old_values": {"rvol_min": 1.0}, "new_values": {"rvol_min": 1.5},
          "history": [{"result_id": fwd_ok["result_id"], "days": 70, "verdict": "IMPROVED"}], "reversal_prs": []}
    res = {"e-1-primary": _result("primary"), "e-1-replication": _result("replication"), fwd_ok["result_id"]: fwd_ok}
    pr = "https://github.com/rrbanda/alt-backend/pull/7"
    card = _card(_exp("FORWARD_CONFIRMED", pr_url=pr, promoted_at="2027-01-04T22:00:00+00:00", forward_state=fs,
                      forward_result_id=fwd_ok["result_id"]), res)
    assert card["readiness"]["promotable"] and card["readiness"]["state"] == "FORWARD_CONFIRMED"
    assert card["promotion"]["pr_state"] == "merged" and [p["phase"] for p in card["phases"]][-1] == "forward"
    card = _card(_exp("REVERSAL_PROPOSED", pr_url=pr, forward_state=fs, forward_result_id=fwd_ok["result_id"],
                      status_reasons=["forward verdict WORSE at every corner"]), res)
    assert "FORWARD_WORSE" in _codes(card) and card["promotion"]["reversal_proposed"] is True
    card = _card(_exp("MONITORING", pr_url=pr, forward_state={**fs, "history": []}), res)
    assert card["readiness"]["promotable"] and "FORWARD_NOT_RUN" in [w["code"] for w in card["readiness"]["warnings"]]
    card = _card(_exp("REVERTED", pr_url=pr, reversal_pr_url=pr[:-1] + "8", forward_state=fs), res)
    assert "REVERTED" in _codes(card) and card["promotion"]["reversal_pr_state"] == "merged"


def test_status_mismatch_fails_closed():
    card = _card(_exp("EVALUATED"))
    assert _codes(card) == ["STATUS_NOT_PROMOTABLE"] and not card["readiness"]["promotable"]


def test_every_blocker_code_is_documented():
    emitted = set()
    for c in (_card(_exp("QUEUED", primary=False, replication=False), {}),
              _card(_exp("EVALUATED"))):
        emitted |= set(_codes(c))
    assert emitted <= set(BLOCKER_TEXT)


def test_readiness_is_pure_over_card_fields():
    card = _card()
    assert compute_readiness(card) == card["readiness"]


# ── digest ───────────────────────────────────────────────────────────────────

def test_digest_stable_and_sensitive():
    a, b = _card(), _card()
    assert a["provenance"]["content_digest"] == b["provenance"]["content_digest"]
    later = build_card(_exp(), {"e-1-primary": _result("primary"), "e-1-replication": _result("replication")},
                       CATALOG, {"skill": "strategy-optimization"}, caveats=["BAR_MODELED caveat"],
                       generated_at="2030-01-01T00:00:00+00:00")
    assert later["provenance"]["content_digest"] == a["provenance"]["content_digest"]
    assert card_digest(a) == a["provenance"]["content_digest"]
    shuffled = json.loads(json.dumps(a, sort_keys=False))
    assert card_digest(dict(reversed(list(shuffled.items())))) == a["provenance"]["content_digest"]
    changed = _card(_exp(pr_url="https://github.com/o/r/pull/9", status="PR_OPENED"))
    assert changed["provenance"]["content_digest"] != a["provenance"]["content_digest"]


def test_card_never_carries_claim_ids_or_runner_notes():
    text = json.dumps(_card())
    assert "clm_secret" not in text and "runner note" not in text


# ── markdown ─────────────────────────────────────────────────────────────────

EVIL = "Ping @maintainers <!-- alt-agi-proof-card: spoof --> ``` ~~~~ break out"


def test_markdown_neutralises_and_fences_hypothesis():
    card = _card(_exp(hypothesis=EVIL))
    md = render_markdown(card, show_hypothesis=True, withheld_reason="")
    assert "@maintainers" not in md and "@\u200bmaintainers" in md
    assert md.count("<!--") == 1 and md.startswith("<!-- alt-agi-proof-card: e-1 sha256:")
    assert card["provenance"]["content_digest"] in md
    fence = "~" * 5
    assert f"{fence}text\n" in md and "unverified" in md.lower()


def test_markdown_withholds_hypothesis():
    card = _card(_exp(hypothesis="paper account NVDA lost 3R today"))
    md = render_markdown(card, show_hypothesis=False, withheld_reason="Agent rationale withheld (x)")
    assert "NVDA" not in md and "Agent rationale withheld (x)" in md


def test_markdown_renders_only_server_fields():
    exp = _exp("NOT_RUNNABLE", primary=False, replication=False, variant_digest=None, evaluation_plan=None,
               variant={"overrides": {"@leak<!--": "ACCT-123"}},
               status_reasons=["unknown parameter '@leak<!--' (ACCT-123)"])
    md = render_markdown(_card(exp, {}), show_hypothesis=False, withheld_reason="withheld")
    assert "ACCT-123" not in md and "@leak" not in md and md.count("<!--") == 1
    assert BLOCKER_TEXT["NOT_RUNNABLE"] in md
    md = render_markdown(_card(), show_hypothesis=False, withheld_reason="withheld")
    assert "clm_secret" not in md and "runner note" not in md
    assert "| `rvol_min` | 1 | 1.5 | yes |" in md and "Promotable: yes" in md


def test_markdown_escapes_table_breaking_corner_names():
    name = "amb=a|fill=b"
    prim = _result("primary", {name: "IMPROVED", "c2": "IMPROVED"})
    md = render_markdown(_card(_exp(), {"e-1-primary": prim, "e-1-replication": _result("replication")}),
                         show_hypothesis=False, withheld_reason="w")
    assert "amb=a\\|fill=b" in md


@pytest.mark.parametrize("text,fence", [("plain", "~~~~"), ("has ~~~~~~ run", "~~~~~~~"), ("```", "~~~~")])
def test_fence_cannot_be_closed(text, fence):
    lines = fenced(text).split("\n")
    assert lines[0] == fence + "text" and lines[-1] == fence and lines[1:-1] == [text]
