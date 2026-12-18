"""Golden: status codes and error bodies (401/403/409/422) for a representative set of
invalid requests. The Phase 1 exception-handler refactor must reproduce these exactly."""
from __future__ import annotations

import copy
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from alt_agi.main import app
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck
from tests.golden import harness as h
from tests.golden._golden import assert_golden


async def _noop_monitor(*a, **k):
    return None


@pytest.fixture
def client(monkeypatch):
    h.apply_settings(monkeypatch)
    db = DuckDatabase(":memory:")
    db.connect()
    h.install_sql_clock(db)
    set_duck(db)
    with patch("alt_agi.main.freshness_mod.run_monitor", new=_noop_monitor):
        yield TestClient(app)
    db.close()


def _intel(**over):
    body = {
        "intelligence_id": "golden-err-1", "producer_run_id": "pipeline-runner-2026-12-16",
        "skill_name": "performance-evaluation", "skill_version": "1.0.0", "model_id": "deterministic",
        "context": h.worker_ctx(), "input_snapshot_ids": [],
        "as_of": h.et(9, 0).isoformat(), "valid_until": "2099-01-01T00:00:00+00:00",
        "status": "INSUFFICIENT_DATA", "evidence": [], "findings": [], "metrics": {},
        "typed_output_type": "PerformanceEvaluation", "typed_output": None, "summary": "golden error base", "limitations": [],
    }
    body.update(over)
    return body


def _evidence(eid="ev-1", observed=None):
    at = observed or h.et(8, 0).isoformat()
    return {"evidence_id": eid, "source": "golden", "source_reference": "ref",
            "observed_at": at, "available_at": at, "description": "e"}


def _snapshot(**over):
    snap = copy.deepcopy(h.candidates_snapshot())
    snap.update(over)
    return snap


def _call(client, method, path, tok=None, **kw):
    headers = h.H(tok) if tok else {}
    resp = client.request(method, path, headers=headers, **kw)
    try:
        body = resp.json()
    except ValueError:
        body = resp.text
    return {"request": f"{method} {path}", "status_code": resp.status_code, "body": body}


def test_error_bodies_golden(client):
    P = h.PIPE_TOK
    ok = _call(client, "POST", "/v1/intelligence", P, json=_intel())
    assert ok["status_code"] == 201, ok
    cases = {
        # ── 401 ──
        "401_missing_token": _call(client, "GET", "/v1/intelligence"),
        "401_unknown_token": _call(client, "GET", "/v1/intelligence", "not-a-real-token-xxxxxxxxxxxx"),
        # ── 403 ──
        "403_read_scope_write": _call(client, "POST", "/v1/intelligence", h.READ_TOK, json=_intel(intelligence_id="x2")),
        "403_write_scope_admin_endpoint": _call(client, "POST", "/v1/risk/halt", P, json={"reason": "x"}),
        "403_environment_forbidden": _call(client, "GET", "/v1/intelligence", h.WORKER_TOK,
                                           params={"environment": "live"}),
        "403_operational_type_by_non_deterministic": _call(
            client, "POST", "/v1/intelligence", h.ADMIN_TOK,
            json=_intel(intelligence_id="x3", typed_output_type="MarketRegimeAssessment",
                        context=h.public_ctx(), producer_run_id="op-1", model_id="manual")),
        "403_agent_snapshot_write": _call(client, "POST", "/v1/snapshots", h.HERMES_TOK,
                                          json=_snapshot(snapshot_id="hermes-snap")),
        # ── 409 ──
        "409_intelligence_conflict": _call(client, "POST", "/v1/intelligence", P,
                                           json=_intel(summary="different content")),
        # ── 422 ──
        "422_valid_until_not_after_as_of": _call(client, "POST", "/v1/intelligence", P,
                                                 json=_intel(intelligence_id="x4", valid_until=h.et(9, 0).isoformat())),
        "422_naive_timestamp": _call(client, "POST", "/v1/intelligence", P,
                                     json=_intel(intelligence_id="x5", as_of="2026-12-16T09:00:00")),
        "422_duplicate_evidence": _call(client, "POST", "/v1/intelligence", P,
                                        json=_intel(intelligence_id="x6", evidence=[_evidence(), _evidence()])),
        "422_future_evidence": _call(client, "POST", "/v1/intelligence", P,
                                     json=_intel(intelligence_id="x7", evidence=[_evidence(observed=h.et(10, 0).isoformat())])),
        "422_unknown_snapshot": _call(client, "POST", "/v1/intelligence", P,
                                      json=_intel(intelligence_id="x8", input_snapshot_ids=["nope"])),
        "422_missing_producer_run_id": _call(client, "POST", "/v1/intelligence", P,
                                             json=_intel(intelligence_id="x9", model_id="some-llm", producer_run_id="")),
        "422_market_strategy_reserved": _call(client, "POST", "/v1/intelligence", P,
                                              json=_intel(intelligence_id="x10",
                                                          context={**h.worker_ctx(), "strategy_id": "__market__"})),
        "422_complete_without_typed_output": _call(client, "POST", "/v1/intelligence", P,
                                                   json=_intel(intelligence_id="x11", status="COMPLETE")),
        "422_paper_actual_wrong_environment": _call(client, "POST", "/v1/intelligence", P,
                                                    json=_intel(intelligence_id="x12",
                                                                context={**h.worker_ctx(), "environment": "live"})),
        "422_supersedes_unknown": _call(client, "POST", "/v1/intelligence", P,
                                        json=_intel(intelligence_id="x13", supersedes_id="missing")),
        "422_snapshot_bad_type": _call(client, "POST", "/v1/snapshots", h.WORKER_TOK,
                                       json=_snapshot(snapshot_id="s-bad", snapshot_type="NOPE")),
        "422_snapshot_available_before_observed": _call(
            client, "POST", "/v1/snapshots", h.WORKER_TOK,
            json=_snapshot(snapshot_id="s-bad2", available_at=h.et(9, 0).isoformat())),
        "422_query_limit_out_of_range": _call(client, "GET", "/v1/intelligence", h.READ_TOK, params={"limit": 0}),
        "422_known_at_naive": _call(client, "GET", "/v1/intelligence", h.READ_TOK,
                                    params={"known_at": "2026-12-16T09:00:00"}),
        "422_event_calendar_bad_date": _call(client, "GET", "/v1/market-data/event-calendar", h.READ_TOK,
                                             params={"session_date": "16-12-2026"}),
        "422_catalyst_vetoes_no_symbols": _call(client, "GET", "/v1/market-data/catalyst-vetoes", h.READ_TOK,
                                                params={"symbols": " , "}),
        "422_experiment_missing_field": _call(client, "POST", "/v1/experiments", P, json={
            "experiment_id": "exp-golden-2", "hypothesis": "h"}),
        "422_experiment_naive_created_at": _call(client, "POST", "/v1/experiments", P, json={
            "experiment_id": "exp-golden", "hypothesis": "h", "baseline_strategy_id": h.STRATEGY, "created_at": "2026-12-16T09:00:00",
            "producer_run_id": "r", "model_id": "deterministic"}),
    }
    assert_golden("errors/representative", cases)
