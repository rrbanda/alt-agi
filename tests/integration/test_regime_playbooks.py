"""Regime playbook variants (variant.playbook = {when, set}): catalog block, validation,
dedupe, claim payloads (primary + forward), promotion items and the proof card. Synthetic."""
from __future__ import annotations

from alt_agi.analytics.experiment_eval import changed_params, validate_variant, variant_digest
from tests.integration.test_agent_tier import client, db  # noqa: F401 — fixtures
from tests.integration.test_experiment_loop import (  # noqa: F401 — fixtures / helpers
    CATALOG,
    READ_TOK,
    RESEARCH_TOK,
    RUNNER_TOK,
    H,
    _claim,
    _exp,
    auth_on,
)

PB_CATALOG = {
    **CATALOG, "catalog_version": "sha256-cat-pb01",
    "params": [*CATALOG["params"],
               {"name": "eod_exit_min_before_close", "type": "int", "current": 15, "min": 5, "max": 30,
                "fidelity_ok": True},
               {"name": "breakeven_at_r", "type": "enum", "current": "none",
                "choices": ["none", "0.5", "1.0", "1.5", "2.0"], "fidelity_ok": True}],
    "playbook": {"conditions": [{"name": "spy_below_sma200", "description": "bear"},
                                {"name": "vix_stress", "description": "vol"}],
                 "params": ["eod_exit_min_before_close", "breakeven_at_r"], "max_set": 3,
                 "measured_on": "regime sessions only", "overrides": "empty"},
}
PB = {"when": "spy_below_sma200", "set": {"eod_exit_min_before_close": 25, "breakeven_at_r": "1.0"}}


async def _publish(client, cat=PB_CATALOG):
    r = await client.put("/v1/experiments/catalog", json=cat, headers=H(RUNNER_TOK))
    assert r.status_code in (200, 201), r.text


def test_validate_and_digest():
    v, errs = validate_variant({"base_preset": "production", "overrides": {}, "playbook": PB}, PB_CATALOG)
    assert errs == [] and v["playbook"] == PB and v["overrides"] == {}
    assert changed_params(v) == PB["set"]
    plain, _ = validate_variant({"base_preset": "production", "overrides": {"eod_exit_min_before_close": 25}},
                                PB_CATALOG)
    # same parameter values, but a playbook is a different experiment than the global change
    assert variant_digest(v, PB_CATALOG) != variant_digest(plain, PB_CATALOG)
    other, _ = validate_variant({"base_preset": "production", "overrides": {},
                                 "playbook": {**PB, "when": "vix_stress"}}, PB_CATALOG)
    assert variant_digest(other, PB_CATALOG) != variant_digest(v, PB_CATALOG)


def test_validation_reasons():
    def reasons(variant, cat=PB_CATALOG):
        return validate_variant({"base_preset": "production", **variant}, cat)[1]
    assert any("no regime playbooks" in r for r in reasons({"overrides": {}, "playbook": PB}, CATALOG))
    assert any("empty overrides" in r for r in reasons({"overrides": {"rvol_min": 1.5}, "playbook": PB}))
    assert any("not a catalog condition" in r
               for r in reasons({"overrides": {}, "playbook": {**PB, "when": "full_moon"}}))
    assert any("not a playbook parameter" in r
               for r in reasons({"overrides": {}, "playbook": {"when": "vix_stress", "set": {"rvol_min": 2.0}}}))
    assert any("equals the current" in r for r in reasons(
        {"overrides": {}, "playbook": {"when": "vix_stress", "set": {"eod_exit_min_before_close": 15}}}))
    assert any("1–3" in r for r in reasons({"overrides": {}, "playbook": {"when": "vix_stress", "set": {}}}))
    assert any("playbook must be" in r for r in reasons({"overrides": {}, "playbook": {"when": "vix_stress"}}))


async def test_playbook_queued_claimed_and_listed(client):
    await _publish(client)
    r = await client.post("/v1/experiments", json=_exp("e-pb", {"overrides": {}, "playbook": PB}),
                          headers=H(RESEARCH_TOK))
    body = r.json()
    assert r.status_code == 201 and body["status"] == "QUEUED", body
    assert body["variant"]["playbook"] == PB
    dup = await client.post("/v1/experiments", json=_exp("e-pb2", {"overrides": {}, "playbook": PB}),
                            headers=H(RESEARCH_TOK))
    assert dup.json().get("duplicate") is True
    claim = await _claim(client)
    assert claim["experiment"]["experiment_id"] == "e-pb"
    assert claim["variant"]["playbook"] == PB and claim["variant"]["overrides"] == {}
    card = (await client.get("/v1/experiments/e-pb/proof", headers=H(READ_TOK))).json()
    assert card["change"]["regime_condition"] == "spy_below_sma200"
    assert {p["name"] for p in card["change"]["parameters"]} == set(PB["set"])
    md = (await client.get("/v1/experiments/e-pb/proof", params={"format": "markdown"},
                           headers=H(READ_TOK))).text
    assert "Regime playbook" in md and "spy_below_sma200" in md


async def test_catalog_without_playbook_is_still_accepted(client):
    await _publish(client, CATALOG)
    r = await client.post("/v1/experiments", json=_exp("e-pbx", {"overrides": {}, "playbook": PB}),
                          headers=H(RESEARCH_TOK))
    assert r.json()["status"] == "NOT_RUNNABLE"


def test_forward_claim_payload_for_playbook():
    from alt_agi.api.experiments import _forward_claim_payload
    exp = {"claim_id": "clm_1", "claim_expires_at": None, "promoted_at": "2030-01-02T21:00:00+00:00",
           "variant": {"base_preset": "production", "overrides": {}, "playbook": PB},
           "forward_state": {"claim": {"window": None, "catalog_version": "sha256-cat-pb01",
                                       "baseline_overrides": {}, "variant_overrides": {}, "playbook": PB}}}
    payload = _forward_claim_payload(exp)
    assert payload["variant"]["playbook"] == PB and payload["variant"]["overrides"] == {}
    assert payload["baseline"]["overrides"] == {}


async def test_forward_window_without_regime_sessions_is_not_a_failure(db):
    import json as _json
    from datetime import datetime as _dt, timezone as _tz

    from alt_agi.storage.experiment_loop import ExperimentLoopRepo

    claim = {"window": {"start": "2030-01-02", "end": "2030-01-20"}}

    def _seed(exp_id: str):
        db._db.execute("INSERT INTO experiment_lifecycle (experiment_id, status, forward_state, created_at, updated_at) "
                       "VALUES (?, 'MONITORING', ?, now(), now())",
                       [exp_id, _json.dumps({"claim": claim, "attempts": 1, "checked_through": None})])

    def _state(exp_id: str) -> dict:
        return _json.loads(db._db.execute("SELECT forward_state FROM experiment_lifecycle WHERE experiment_id=?",
                                          [exp_id]).fetchone()[0])

    now = _dt(2030, 1, 21, tzinfo=_tz.utc)
    _seed("e-noreg")
    ExperimentLoopRepo._forward_fail_sync(
        db._db, "e-noreg", "ValueError: NO_REGIME_SESSIONS: no vix_stress sessions in 2030-01-02..2030-01-20",
        now, 3)
    st = _state("e-noreg")
    assert st["checked_through"] == "2030-01-20" and st["attempts"] == 0 and st["last_error"] is None
    assert "NO_REGIME_SESSIONS" in st["last_note"]
    # any other error still consumes an attempt
    _seed("e-err")
    ExperimentLoopRepo._forward_fail_sync(db._db, "e-err", "RuntimeError: boom", now, 3)
    st = _state("e-err")
    assert st["attempts"] == 2 and st["checked_through"] is None



def test_playbook_rejects_not_backtestable_and_fidelity_blocked():
    cat = {**PB_CATALOG,
           "params": [*[p for p in PB_CATALOG["params"] if p["name"] != "breakeven_at_r"],
                      {"name": "breakeven_at_r", "type": "enum", "current": "none",
                       "choices": ["none", "0.5", "1.0"], "fidelity_ok": False}],
           "fidelity": {"status": "partial", "gaps": [{"text": "breakeven bar-resolution", "affects": ["breakeven_at_r"]}]},
           "not_backtestable": [*PB_CATALOG["not_backtestable"], "eod_exit_min_before_close"]}
    _, r1 = validate_variant({"base_preset": "production", "overrides": {},
                              "playbook": {"when": "vix_stress", "set": {"breakeven_at_r": "1.0"}}}, cat)
    assert any("fidelity_ok is false" in r for r in r1)
    _, r2 = validate_variant({"base_preset": "production", "overrides": {},
                              "playbook": {"when": "vix_stress", "set": {"eod_exit_min_before_close": 25}}}, cat)
    assert any("not backtestable" in r for r in r2)
