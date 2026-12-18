"""Regression tests for the audit findings fix PR: forged lever/gate evidence, copilot
proof-card leak, catalyst-veto EDGAR budget, CIK TTL, startup role checks, COPILOT_ANSWER
reads, experiment_id format. Synthetic data only."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import date, datetime, timedelta, timezone

import pytest

from alt_agi.agent_tier import service
from alt_agi.api.snapshots import snapshot_row
from alt_agi.config import settings
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_repositories import IntelligenceRepo, SnapshotRepo
from tests.integration.test_agent_tier import client, db  # noqa: F401 — fixtures

WORKER_TOK = "orb-worker-token-0123456789abcdef"
INTRUDER_TOK = "intruder-token-0123456789abcdef"
READ_TOK = "dashboard-token-0123456789abcdef"
ADMIN_TOK = "operator-token-0123456789abcdef"
PIPE_TOK = "pipeline-token-0123456789abcdef"
RUNNER_TOK = "runner-token-0123456789abcdef"
UI_TOK = "alt-ui-token-0123456789abcdef"
HERMES_TOK = "hermes-token-0123456789abcdef"
TOKENS = json.dumps([
    {"name": "orb-worker", "token": WORKER_TOK, "scopes": ["write"], "environments": ["paper"]},
    {"name": "intruder", "token": INTRUDER_TOK, "scopes": ["write"]},
    {"name": "dashboard", "token": READ_TOK, "scopes": ["read"]},
    {"name": "operator", "token": ADMIN_TOK, "scopes": ["admin"]},
    {"name": "pipeline", "token": PIPE_TOK, "scopes": ["write"]},
    {"name": "experiment-runner", "token": RUNNER_TOK, "scopes": ["write"]},
    {"name": "alt-ui", "token": UI_TOK, "scopes": ["write"], "environments": ["paper"]},
    {"name": "hermes", "token": HERMES_TOK, "scopes": ["write"], "environments": ["paper"]},
])
SD = "2030-01-02"


def H(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(autouse=True)
def auth_on(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "API_TOKENS", TOKENS)
    monkeypatch.setattr(settings, "API_TOKEN", "")
    monkeypatch.setattr(settings, "PIPELINE_API_TOKEN", PIPE_TOK)
    monkeypatch.setattr(settings, "DETERMINISTIC_PRODUCERS", "pipeline")
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes")
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "")
    monkeypatch.setattr(settings, "TRADE_SNAPSHOT_PRODUCERS", "orb-worker")
    monkeypatch.setattr(settings, "EXPERIMENT_RUNNER_PRINCIPALS", "experiment-runner")
    monkeypatch.setattr(settings, "EXPERIMENT_PROMOTER_PRINCIPALS", "experiment-promoter")
    monkeypatch.setattr(settings, "COPILOT_PRINCIPALS", "alt-ui")
    from alt_agi.api import event_risk, ratelimit
    ratelimit.reset()
    event_risk._reset_veto_budget()
    service.state().active = None
    yield
    service.state().active = None


def _ctx(source_type: str = "PAPER_ACTUAL", env: str = "paper", session_id: str = "sess-1") -> dict:
    return {"installation_id": "alt-backend", "environment": env, "account_ref": "ACCT",
            "strategy_id": "ALT-ORB-01", "strategy_version": "1.0.0", "config_digest": "d",
            "session_id": session_id, "session_date": SD, "data_feed": "iex", "source_type": source_type}


def _snap(snap_id: str, stype: str, payload: dict | None = None, **ctx) -> dict:
    return {"snapshot_id": snap_id, "snapshot_type": stype, "context": _ctx(**ctx),
            "observed_at": "2030-01-02T21:10:00Z", "available_at": "2030-01-02T21:10:00Z",
            "quality": "COMPLETE", "payload": payload or {"session_date": SD}, "source_ref": "test"}


# ── 1. forged lever / gate evidence ──────────────────────────────────────────

@pytest.mark.parametrize("stype", ["TRADE_OUTCOME", "DECISION", "SIGNALS"])
async def test_public_observation_trade_evidence_rejected(client, stype):
    body = _snap(f"forged-{stype}", stype, source_type="PUBLIC_OBSERVATION")
    r = await client.post("/v1/snapshots", json=body, headers=H(WORKER_TOK))
    assert r.status_code == 422, r.text
    assert "PAPER_ACTUAL" in r.text


@pytest.mark.parametrize("stype", ["TRADE_OUTCOME", "DECISION", "SIGNALS"])
async def test_untrusted_writer_cannot_post_trade_evidence(client, stype):
    r = await client.post("/v1/snapshots", json=_snap(f"x-{stype}", stype), headers=H(INTRUDER_TOK))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "UNTRUSTED_SNAPSHOT_PRODUCER"
    ok = await client.post("/v1/snapshots", json=_snap(f"w-{stype}", stype), headers=H(WORKER_TOK))
    assert ok.status_code == 201, ok.text
    assert (await client.post("/v1/snapshots", json=_snap(f"p-{stype}", stype),
                              headers=H(PIPE_TOK))).status_code == 201
    assert (await client.post("/v1/snapshots", json=_snap(f"a-{stype}", stype),
                              headers=H(ADMIN_TOK))).status_code == 201


async def test_skip_replay_via_snapshots_is_runner_only(client):
    body = _snap("sr-forged", "SKIP_REPLAY", source_type="SHADOW_SIMULATION")
    assert (await client.post("/v1/snapshots", json=body, headers=H(INTRUDER_TOK))).status_code == 403
    assert (await client.post("/v1/snapshots", json=body, headers=H(ADMIN_TOK))).status_code == 403
    pub = _snap("sr-pub", "SKIP_REPLAY", source_type="PUBLIC_OBSERVATION")
    assert (await client.post("/v1/snapshots", json=pub, headers=H(ADMIN_TOK))).status_code == 422


async def _insert(db, snap_id, stype, produced_by, payload=None, **ctx):
    row = snapshot_row(_snap(snap_id, stype, payload, **ctx))
    row["produced_by"] = produced_by
    assert await SnapshotRepo(db).insert(row) == "created"


async def test_loaders_ignore_public_and_untrusted_rows(db):
    from alt_agi.analytics.intel_gate_value import load_inputs
    from alt_agi.analytics.lever_value import load_signal_snapshots
    for stype in ("TRADE_OUTCOME", "DECISION", "SIGNALS"):
        await _insert(db, f"good-{stype}", stype, "orb-worker")
        await _insert(db, f"legacy-{stype}", stype, None)
        await _insert(db, f"pub-{stype}", stype, "intruder", source_type="PUBLIC_OBSERVATION", env="paper")
        await _insert(db, f"bad-{stype}", stype, "intruder")
    await _insert(db, "sr-good", "SKIP_REPLAY", "experiment-runner", source_type="SHADOW_SIMULATION")
    await _insert(db, "sr-bad", "SKIP_REPLAY", "intruder", source_type="SHADOW_SIMULATION")
    await _insert(db, "sr-pub", "SKIP_REPLAY", "experiment-runner", source_type="PUBLIC_OBSERVATION")

    inputs = await load_inputs(db, environment="paper", strategy_id="ALT-ORB-01")
    assert {s["snapshot_id"] for s in inputs.trade_snapshots} == {"good-TRADE_OUTCOME", "legacy-TRADE_OUTCOME"}
    assert {s["snapshot_id"] for s in inputs.decision_snapshots} == {"good-DECISION", "legacy-DECISION"}
    sig = await load_signal_snapshots(db, environment="paper", strategy_id="ALT-ORB-01")
    assert {s["snapshot_id"] for s in sig} == {"good-SIGNALS", "legacy-SIGNALS"}
    rep = await load_signal_snapshots(db, environment="paper", strategy_id="ALT-ORB-01",
                                      snapshot_type="SKIP_REPLAY")
    assert {s["snapshot_id"] for s in rep} == {"sr-good"}
    # no environment: nothing account-scoped, and the forged PUBLIC_OBSERVATION rows stay out
    assert (await load_inputs(db, environment=None, strategy_id="ALT-ORB-01")).trade_snapshots == []


async def test_skip_replay_endpoint_stamps_runner(client, db):
    body = {"session_date": SD, "items": [{"symbol": "AAAA", "lever_id": "catalyst_veto",
                                           "decision": "CATALYST_VETO:S-1", "sim_filled": True,
                                           "sim_quantity": 1, "sim_pnl_gross": -5.0}]}
    r = await client.post("/v1/analytics/levers/skip-replays", json=body, headers=H(RUNNER_TOK))
    assert r.status_code == 201, r.text
    row = await SnapshotRepo(db).get_by_id(r.json()["snapshot_id"])
    assert row["produced_by"] == "experiment-runner"


async def test_planted_row_does_not_block_post_close_import(db):
    from alt_agi.agent_tier import post_close_import as pci
    await _insert(db, "planted-ex", "EXECUTIONS", "intruder", session_id="be-sess-9")
    await _insert(db, "planted-pub", "EXECUTIONS", "orb-worker", session_id="be-sess-9",
                  source_type="PUBLIC_OBSERVATION")
    assert await pci._existing("EXECUTIONS", "be-sess-9") is None
    await _insert(db, "real-ex", "EXECUTIONS", "pipeline", session_id="be-sess-9")
    assert await pci._existing("EXECUTIONS", "be-sess-9") == "real-ex"
    await _insert(db, "planted-to", "TRADE_OUTCOME", "intruder")
    assert await pci._trade_outcome_for(SD) is None


# ── 2. proof card: copilot-proposed hypothesis is withheld ───────────────────

async def test_copilot_proposed_hypothesis_never_in_markdown(client, db):
    marker = "PRIVATE-OPERATOR-MARKER-7f3a"
    run_id = "agr_copilotprop001"
    repo = AgentRunRepo(db)
    await repo.create(run_id=run_id, skill="strategy-copilot", trigger="copilot",
                      args={"untrusted_user_request": f"please test {marker}", "environment": "paper"},
                      session_date="2026-12-15", requested_by="alt-ui")
    await repo.finish(run_id, status="completed", verified=True)
    from alt_agi.storage.experiment_loop import ExperimentLoopRepo
    spec = {"experiment_id": "e-copilot-leak", "hypothesis": f"Because the operator said {marker}",
            "baseline_strategy_id": "ALT-ORB-01", "created_at": "2026-12-16T21:00:00Z",
            "model_id": "agent:hermes-agent", "producer_run_id": run_id}
    await ExperimentLoopRepo(db).create(spec=spec, lifecycle={"status": "NOT_RUNNABLE",
                                                              "status_reasons": ["test"]},
                                        enforce_agent_limits=False, max_queued=10, max_per_run=10)
    r = await client.get("/v1/experiments/e-copilot-leak/proof", params={"format": "markdown"},
                         headers=H(ADMIN_TOK))
    assert r.status_code == 200, r.text
    assert marker not in r.text
    assert "copilot run" in r.text


# ── 3. catalyst veto: session_date, symbol budget, EDGAR throttle ────────────

async def test_catalyst_veto_session_date_restricted_and_budgeted(client, monkeypatch):
    from alt_agi.market_calendar import previous_trading_day, session_date_et
    from alt_agi.pipeline import catalyst_veto as cv

    async def fake(session_date, symbols, **kw):
        return {"vetoed": [], "symbols": {s: {} for s in symbols}}
    monkeypatch.setattr(cv, "check_symbols", fake)
    today = date.fromisoformat(session_date_et())
    path = "/v1/market-data/catalyst-vetoes"
    for sd in (today.isoformat(), previous_trading_day(today).isoformat()):
        assert (await client.get(path, params={"symbols": "AAAA", "session_date": sd},
                                 headers=H(READ_TOK))).status_code == 200
    for sd in ((today - timedelta(days=30)).isoformat(), (today + timedelta(days=1)).isoformat(), "2030-01-03"):
        if sd in (today.isoformat(), previous_trading_day(today).isoformat()):
            continue
        r = await client.get(path, params={"symbols": "AAAA", "session_date": sd}, headers=H(READ_TOK))
        assert r.status_code == 422, (sd, r.text)

    monkeypatch.setattr(settings, "CATALYST_VETO_SYMBOL_BUDGET", 5)
    from alt_agi.api import event_risk
    event_risk._reset_veto_budget()
    assert (await client.get(path, params={"symbols": "A,B,C"}, headers=H(READ_TOK))).status_code == 200
    over = await client.get(path, params={"symbols": "D,E,F"}, headers=H(READ_TOK))
    assert over.status_code == 429 and over.headers.get("retry-after")
    # symbols, not requests, are counted: 2 more fit
    assert (await client.get(path, params={"symbols": "D,E"}, headers=H(READ_TOK))).status_code == 200
    # per principal
    assert (await client.get(path, params={"symbols": "A,B,C"}, headers=H(ADMIN_TOK))).status_code == 200


def test_veto_budget_window_expires():
    from alt_agi.api import event_risk
    event_risk._reset_veto_budget()
    budget = settings.CATALYST_VETO_SYMBOL_BUDGET
    window = settings.CATALYST_VETO_BUDGET_WINDOW_SECONDS
    assert event_risk._charge_veto_budget("p", budget, now=1000.0) is None
    assert event_risk._charge_veto_budget("p", 1, now=1001.0) is not None
    assert event_risk._charge_veto_budget("p", 1, now=1000.0 + window + 0.1) is None


async def test_edgar_throttle_spaces_concurrent_requests(monkeypatch):
    from alt_agi.adapters import sec_edgar
    sent: list[float] = []

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {}

    class _Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None, params=None):
            sent.append(time.monotonic())
            return _Resp()

    monkeypatch.setattr(sec_edgar.httpx, "AsyncClient", _Client)
    monkeypatch.setattr(sec_edgar.edgar_state(), "next_request_slot", 0.0)
    a = sec_edgar.SecEdgarAdapter()
    await asyncio.gather(*(a._get("https://data.sec.gov/x") for _ in range(4)))
    sent.sort()
    gaps = [b - a_ for a_, b in zip(sent, sent[1:])]
    assert len(sent) == 4 and min(gaps) >= sec_edgar._MIN_REQUEST_GAP - 0.01, gaps


# ── 4. catalyst veto rule changes, CIK TTL ───────────────────────────────────

def test_veto_rule_changes():
    from alt_agi.pipeline import catalyst_veto as cv
    since = cv.window_start(date(2030, 1, 3))
    until = datetime(2030, 1, 3, 16, 0, tzinfo=timezone.utc)

    def f(form, items=()):
        return {"form": form, "accepted_at": "2030-01-03T10:15:00.000Z", "items": list(items)}
    # (a) 8-K/A never vetoes; the original 8-K does
    assert not cv.assess([f("8-K/A", ["1.03"])], sic="2834", since=since, until=until)["veto"]
    assert cv.assess([f("8-K", ["1.03"])], sic="2834", since=since, until=until)["veto"]
    # (b) S-1 from trusts / filers without SIC is exempt
    for sic in (None, "", "6221", "6189", "6726"):
        assert not cv.assess([f("S-1")], sic=sic, since=since, until=until)["veto"], sic
    assert cv.assess([f("S-1")], sic="2834", since=since, until=until)["veto"]
    # (c) item 3.02 is observe-only
    out = cv.assess([f("8-K", ["3.02"])], sic="2834", since=since, until=until)
    assert not out["veto"] and out["observed"] == ["UNREGISTERED_EQUITY_SALE"]


async def test_cik_cache_expires_after_24h(monkeypatch):
    from alt_agi.adapters import sec_edgar
    from alt_agi.adapters.sec_edgar import SecEdgarAdapter
    downloads = []

    async def fake_get(self, url, params=None):
        downloads.append(url)
        return {"0": {"ticker": "AAAA", "cik_str": 7 if len(downloads) == 1 else 8}}
    monkeypatch.setattr(SecEdgarAdapter, "_get", fake_get)
    monkeypatch.setattr(SecEdgarAdapter, "_cik_cache", {})
    a = SecEdgarAdapter()
    assert await a.lookup_cik("AAAA") == ("0000000007", None)
    assert await a.lookup_cik("ZZZZ") == (None, None)          # answered from the fresh download
    assert len(downloads) == 1
    real = time.monotonic
    monkeypatch.setattr(sec_edgar.time, "monotonic", lambda: real() + sec_edgar.CIK_CACHE_TTL_SECONDS + 5)
    assert await a.lookup_cik("AAAA") == ("0000000008", None)  # re-downloaded after 24 h
    assert len(downloads) == 2


# ── 4e. runner / promoter must be distinct ───────────────────────────────────

def test_runner_and_promoter_must_be_disjoint(monkeypatch):
    from alt_agi.main import _experiment_role_problems
    monkeypatch.setattr(settings, "EXPERIMENT_PROMOTER_PRINCIPALS", "experiment-runner")
    assert any("overlap" in p and "PROMOTER" in p for p in _experiment_role_problems())
    monkeypatch.setattr(settings, "EXPERIMENT_PROMOTER_PRINCIPALS", "experiment-promoter")
    assert not any("PROMOTER_PRINCIPALS overlap" in p for p in _experiment_role_problems())


# ── 4g. COPILOT_ANSWER reads through /v1/intelligence ────────────────────────

async def test_copilot_answer_reads_follow_requester_rule(client, db):
    run_id = "agr_copilotans0001"
    repo = AgentRunRepo(db)
    await repo.create(run_id=run_id, skill="operator-copilot", trigger="copilot",
                      args={"untrusted_user_request": "why no trades", "environment": "paper"},
                      session_date="2026-12-15", requested_by="alt-ui")
    now = datetime.now(timezone.utc)
    row = {"intelligence_id": "copilot-answer-1", "producer_run_id": run_id, "skill_name": "operator-copilot",
           "skill_version": "1", "model_id": "agent:hermes-agent", **_ctx(),
           "as_of": now, "valid_until": now + timedelta(days=1), "status": "COMPLETE",
           "typed_output_type": "AdvisoryAnalysis",
           "typed_output": {"analysis_kind": "COPILOT_ANSWER", "copilot_answer": {"answer": "private"}}}
    assert await IntelligenceRepo(db).insert(row) == "created"
    path = "/v1/intelligence/copilot-answer-1"
    assert (await client.get(path, headers=H(READ_TOK))).status_code == 403
    assert (await client.get(path, headers=H(HERMES_TOK))).status_code == 403
    assert (await client.get(path, headers=H(UI_TOK))).status_code == 200
    assert (await client.get(path, headers=H(ADMIN_TOK))).status_code == 200
    params = {"environment": "paper", "typed_output_type": "AdvisoryAnalysis"}
    for p in ("/v1/intelligence", "/v1/intelligence/history"):
        listed = (await client.get(p, params=params, headers=H(READ_TOK))).json()["items"]
        assert all(i["intelligence_id"] != "copilot-answer-1" for i in listed), p
        listed = (await client.get(p, params=params, headers=H(UI_TOK))).json()["items"]
        assert any(i["intelligence_id"] == "copilot-answer-1" for i in listed), p


# ── 4h. experiment_id format ─────────────────────────────────────────────────

@pytest.mark.parametrize("exp_id", ["../etc", "has space", "a/b", "x" * 201, "<!--", 7])
async def test_experiment_id_format_validated(client, exp_id):
    body = {"experiment_id": exp_id, "hypothesis": "h", "baseline_strategy_id": "ALT-ORB-01",
            "created_at": "2026-12-16T21:00:00Z"}
    r = await client.post("/v1/experiments", json=body, headers=H(ADMIN_TOK))
    assert r.status_code == 422, r.text
