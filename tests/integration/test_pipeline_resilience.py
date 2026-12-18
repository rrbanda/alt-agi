"""Pipeline resilience (trading-domain correctness):

1. A premarket regime that failed (INSUFFICIENT_DATA) is retried and superseded once
   data returns — it is no longer locked in until the open.
2. Regular-session eligibility halt re-check supersedes the record only when a
   symbol's halt_status changes.
3. Eligibility assesses the union of every same-session scan's symbols.
4. A missing session ranking by 09:45 ET is reported by /v1/ops/freshness.
5. A snapshot with an empty context.account_ref gets a 422 naming the field.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")

from alt_agi.adapters import nasdaq_public as nq  # noqa: E402
from alt_agi.main import app  # noqa: E402
from alt_agi.market_calendar import ET  # noqa: E402
from alt_agi.ops.freshness import evaluate  # noqa: E402
from alt_agi.pipeline import runner as runner_mod  # noqa: E402
from alt_agi.pipeline.deterministic import DeterministicSkillRunner  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402
from tests.fixtures.event_payloads import RETRIEVED, fixture_providers  # noqa: E402
from tests.unit.test_decision_layer import _regime_get  # noqa: E402

ELIG_SESSION = "2026-12-16"


async def _noop_monitor(*a, **k):
    return None


@pytest.fixture
def client():
    db = DuckDatabase(":memory:")
    db.connect()
    set_duck(db)
    with patch("alt_agi.main.freshness_mod.run_monitor", new=_noop_monitor):
        yield TestClient(app)
    db.close()


def _public_ctx(session: str) -> dict:
    return {"installation_id": "pipeline-runner-01", "environment": "public", "account_ref": "",
            "strategy_id": "__market__", "strategy_version": "1.1.0", "config_digest": "",
            "session_date": session, "data_feed": "public", "source_type": "PUBLIC_OBSERVATION"}


def _wire(runner: DeterministicSkillRunner, client: TestClient, other_get=None) -> DeterministicSkillRunner:
    """/v1/intelligence* → the real app; everything else → ``other_get``."""
    def _get(path, params=None):
        params = dict(params or {})
        if path.startswith("/v1/intelligence"):
            if path == "/v1/intelligence":
                params.setdefault("environment", "public")
            resp = client.get(path, params=params)
            resp.raise_for_status()
            return resp.json()
        return other_get(path, params)

    def _post(path, body):
        if path == "/v1/analytics/market":
            return {"spy_realized_vol_annualized": "0.12"}
        resp = client.post(path, json=body)
        assert resp.status_code in (200, 201), resp.text
        return resp.json()

    runner._get = _get
    runner._post = _post
    return runner


# ── 1. premarket regime retry ─────────────────────────────────────────────────

REGIME_SESSION = "2027-03-16"   # future session: records stay unexpired vs. the wall clock


def _yahoo_down():
    up = _regime_get([])

    def fake(path, params=None):
        if path == "/v1/market-data/regime-inputs":
            return {"spy_available": False, "limitations": ["yahoo down"]}
        return up(path, params)
    return fake


def _regime_records(client) -> list[dict]:
    return client.get("/v1/intelligence/history", params={
        "typed_output_type": "MarketRegimeAssessment", "strategy_id": "__market__", "limit": "50",
    }).json()["items"]


def test_failed_premarket_regime_is_retried_and_superseded(client):
    t1 = datetime(2027, 3, 16, 12, 5, tzinfo=timezone.utc)    # 08:05 ET (EDT)
    t2 = datetime(2027, 3, 16, 12, 7, tzinfo=timezone.utc)
    t3 = datetime(2027, 3, 16, 12, 9, tzinfo=timezone.utc)

    def run(at, other):
        r = DeterministicSkillRunner(base_url="http://test", token="t",
                                     strategy_context=_public_ctx(REGIME_SESSION), session_date=REGIME_SESSION)
        _wire(r, client, other)
        with patch("alt_agi.pipeline.deterministic._now_utc", return_value=at):
            return r.run_market_regime()

    first = run(t1, _yahoo_down())
    assert first["status"] == "INSUFFICIENT_DATA"
    assert first["intelligence_id"] == f"market-regime-{REGIME_SESSION}"

    # Yahoo still down: no new record stacked, existing returned
    second = run(t2, _yahoo_down())
    assert second["created"] is False
    assert second["existing"]["intelligence_id"] == f"market-regime-{REGIME_SESSION}"
    assert len(_regime_records(client)) == 1

    # Data back: COMPLETE record supersedes the INSUFFICIENT_DATA one (-r<ts>)
    third = run(t3, _regime_get([]))
    assert third["status"] == "COMPLETE"
    assert third["intelligence_id"] == f"market-regime-{REGIME_SESSION}-r{int(t3.timestamp())}"
    assert third["supersedes_id"] == f"market-regime-{REGIME_SESSION}"
    current = client.get("/v1/intelligence", params={
        "typed_output_type": "MarketRegimeAssessment", "strategy_id": "__market__",
        "session_date": REGIME_SESSION, "environment": "public",
    }).json()["items"]
    assert [c["intelligence_id"] for c in current] == [third["intelligence_id"]]

    # COMPLETE now: further premarket runs are idempotent
    fourth = run(datetime(2027, 3, 16, 12, 11, tzinfo=timezone.utc), _regime_get([]))
    assert fourth["created"] is False and fourth["existing"]["intelligence_id"] == third["intelligence_id"]


class _FixedDT(datetime):
    fixed: datetime

    @classmethod
    def now(cls, tz=None):
        return cls.fixed.astimezone(tz) if tz else cls.fixed


async def test_runner_marks_regime_done_only_on_complete(monkeypatch):
    results = [{"status": "INSUFFICIENT_DATA", "created": True},
               {"created": False, "existing": {"status": "INSUFFICIENT_DATA"}},
               {"status": "COMPLETE", "created": True}]
    calls = []

    def fake_run(self):
        calls.append(1)
        return results[len(calls) - 1]

    monkeypatch.setattr(DeterministicSkillRunner, "run_market_regime", fake_run)
    monkeypatch.setattr(runner_mod.state(), "last_premarket_regime_date", None)
    monkeypatch.setattr(runner_mod.state(), "last_premarket_regime_attempt", None)
    _FixedDT.fixed = datetime(2026, 12, 16, 8, 5, tzinfo=ET)
    monkeypatch.setattr(runner_mod, "datetime", _FixedDT)
    clock = [1000.0]
    monkeypatch.setattr(runner_mod.time, "monotonic", lambda: clock[0])

    await runner_mod._run_premarket_regime_if_needed(ELIG_SESSION, "http://x", "t")
    assert runner_mod.state().last_premarket_regime_date is None          # INSUFFICIENT → not done
    await runner_mod._run_premarket_regime_if_needed(ELIG_SESSION, "http://x", "t")
    assert len(calls) == 1                                          # throttled (< 120 s)
    clock[0] += runner_mod.PREMARKET_REGIME_RETRY_SECONDS
    await runner_mod._run_premarket_regime_if_needed(ELIG_SESSION, "http://x", "t")
    assert len(calls) == 2 and runner_mod.state().last_premarket_regime_date is None
    clock[0] += runner_mod.PREMARKET_REGIME_RETRY_SECONDS
    await runner_mod._run_premarket_regime_if_needed(ELIG_SESSION, "http://x", "t")
    assert runner_mod.state().last_premarket_regime_date == ELIG_SESSION
    clock[0] += runner_mod.PREMARKET_REGIME_RETRY_SECONDS
    await runner_mod._run_premarket_regime_if_needed(ELIG_SESSION, "http://x", "t")
    assert len(calls) == 3                                          # done for the day

    # created=False without "existing" (idempotent replay read-back) carries the status
    monkeypatch.setattr(runner_mod.state(), "last_premarket_regime_date", None)
    results.append({"created": False, "status": "COMPLETE", "intelligence_id": "x"})
    clock[0] += runner_mod.PREMARKET_REGIME_RETRY_SECONDS
    await runner_mod._run_premarket_regime_if_needed(ELIG_SESSION, "http://x", "t")
    assert len(calls) == 4 and runner_mod.state().last_premarket_regime_date == ELIG_SESSION

    # Retries are bounded by the 09:28 window
    monkeypatch.setattr(runner_mod.state(), "last_premarket_regime_date", None)
    _FixedDT.fixed = datetime(2026, 12, 16, 9, 29, tzinfo=ET)
    clock[0] += runner_mod.PREMARKET_REGIME_RETRY_SECONDS
    await runner_mod._run_premarket_regime_if_needed(ELIG_SESSION, "http://x", "t")
    assert len(calls) == 4


# ── 2 + 3. eligibility: scan union and regular-session halt re-check ─────────

ROWS = [
    {"symbol": "JBL", "close": 220.0, "avg_volume_10d": 1_500_000},
    {"symbol": "MEGL", "close": 8.0, "avg_volume_10d": 5_000_000},
    {"symbol": "MGN", "close": 20.0, "avg_volume_10d": 10_000_000},
]


def _elig_ctx() -> dict:
    return _public_ctx(ELIG_SESSION)   # production: runner._public_ctx (strategy __market__)


def _post_scan(client, iid, rows, supersedes=None, close_override=None):
    now = datetime.now(timezone.utc).isoformat()
    cands = [{**r, "rank": i + 1, "static_eligible": True} for i, r in enumerate(rows)]
    if close_override:
        cands = [{**c, "close": close_override.get(c["symbol"], c["close"])} for c in cands]
    resp = client.post("/v1/intelligence", json={
        "intelligence_id": iid, "supersedes_id": supersedes, "producer_run_id": "t",
        "skill_name": "premarket-scan", "skill_version": "1.0.0", "model_id": "deterministic",
        "context": _elig_ctx(), "input_snapshot_ids": [], "as_of": now,
        "valid_until": "2099-01-01T00:00:00+00:00", "status": "COMPLETE", "evidence": [], "findings": [],
        "metrics": {"scan_slot": "late" if supersedes else "early"}, "typed_output_type": "PremktScanResult",
        "typed_output": {"session_date": ELIG_SESSION, "scan_time": now, "total_scanned": len(rows),
                         "candidates": cands},
        "summary": "scan",
    })
    assert resp.status_code in (200, 201), resp.text


def _elig_runner(client) -> DeterministicSkillRunner:
    r = DeterministicSkillRunner(base_url="http://test", token="t", strategy_context=_elig_ctx(),
                                 session_date=ELIG_SESSION)
    return _wire(r, client)


def _current_elig(client) -> dict:
    body = client.get("/v1/market-data/eligibility", params={"session_date": ELIG_SESSION}).json()
    assert body["published"] is True
    return body


def test_eligibility_assesses_union_of_session_scans(client):
    _post_scan(client, f"premarket-scan-{ELIG_SESSION}", ROWS)                       # early
    late_rows = [ROWS[0], {"symbol": "LEN", "close": 120.0, "avg_volume_10d": 2_000_000}]
    _post_scan(client, f"premarket-scan-{ELIG_SESSION}-r2", late_rows,
               supersedes=f"premarket-scan-{ELIG_SESSION}", close_override={"JBL": 4.0})
    res = _elig_runner(client).run_eligibility(providers=fixture_providers())
    assert res["status"] == "COMPLETE"
    elig = _current_elig(client)["eligibility"]
    syms = {s["symbol"]: s for s in elig["symbols"]}
    assert set(syms) == {"JBL", "LEN", "MEGL", "MGN"}           # early-only MEGL/MGN still assessed
    assert [s["symbol"] for s in elig["symbols"]][:2] == ["JBL", "LEN"]   # latest scan first
    assert syms["JBL"]["price"] == 4.0                          # latest scan's row wins
    assert elig["scan_intelligence_id"] == f"premarket-scan-{ELIG_SESSION}-r2"


def _halts(extra: list[dict] | None = None, drop: set[str] | None = None, available: bool = True):
    base = [h for h in nq.parse_halts(_halts_xml()) if h["symbol"] not in (drop or set())]
    return lambda: {"available": available, "halts": base + list(extra or []) if available else [],
                    "retrieved_at": RETRIEVED.isoformat(), "source_url": nq.HALTS_URL,
                    "error": None if available else "NASDAQ_HALTS_UNAVAILABLE: down"}


def _halts_xml() -> str:
    from tests.fixtures.event_payloads import text  # noqa: PLC0415
    return text("nasdaqtrader_tradehalts.xml")


def test_halt_refresh_supersedes_only_on_halt_status_change(client):
    _post_scan(client, f"premarket-scan-{ELIG_SESSION}", ROWS)
    runner = _elig_runner(client)
    first = runner.run_eligibility(providers=fixture_providers())
    first_id = first["intelligence_id"]
    assert {s["symbol"]: s["halt_status"] for s in _current_elig(client)["eligibility"]["symbols"]}["MGN"] == "HALTED"

    # Same halts → no churn
    same = runner.run_eligibility_halt_refresh(providers=fixture_providers(halts=_halts()))
    assert same["created"] is False and same.get("unchanged") is True
    # Feed down → keep the existing record
    down = runner.run_eligibility_halt_refresh(providers=fixture_providers(halts=_halts(available=False)))
    assert down["created"] is False
    assert _current_elig(client)["intelligence_id"] == first_id

    # JBL halted intraday → superseded, JBL blocked, other fields recomputed consistently
    new_halt = {"symbol": "JBL", "market": "NYSE", "reason_code": "LUDP",
                "halted_at": datetime.now(timezone.utc).isoformat(), "resumption_trade_at": None}
    changed = runner.run_eligibility_halt_refresh(providers=fixture_providers(halts=_halts(extra=[new_halt])))
    assert changed["created"] is True and changed["halt_changes"] == {"JBL": ["NOT_HALTED", "HALTED"]}
    body = _current_elig(client)
    assert body["intelligence_id"] == changed["intelligence_id"] != first_id
    syms = {s["symbol"]: s for s in body["eligibility"]["symbols"]}
    assert syms["JBL"]["halt_status"] == "HALTED" and syms["JBL"]["eligible"] is False
    assert syms["MEGL"]["split_within_2_sessions"] is True     # unchanged fields preserved
    stored = client.get(f"/v1/intelligence/{changed['intelligence_id']}").json()
    assert stored["supersedes_id"] == first_id and stored["metrics"]["halted_count"] == 2

    # Repeat with the same feed → idempotent
    again = runner.run_eligibility_halt_refresh(providers=fixture_providers(halts=_halts(extra=[new_halt])))
    assert again["created"] is False and again.get("unchanged") is True


async def test_halt_refresh_slot_runs_every_5_minutes_in_session(monkeypatch):
    calls = []
    monkeypatch.setattr(DeterministicSkillRunner, "run_eligibility_halt_refresh",
                        lambda self: calls.append(1) or {"created": False, "unchanged": True})
    monkeypatch.setattr(runner_mod.state(), "last_eligibility_halt_slot", None)
    monkeypatch.setattr(runner_mod.state(), "halt_refresh_task", None)
    monkeypatch.setattr(runner_mod, "datetime", _FixedDT)

    async def at(day, hh, mm):
        _FixedDT.fixed = datetime(*day, hh, mm, tzinfo=ET)
        await runner_mod._run_eligibility_halt_refresh_if_needed("x", "http://x", "t")
        if runner_mod.state().halt_refresh_task is not None:
            await runner_mod.state().halt_refresh_task

    await at((2026, 12, 16), 9, 29)
    assert calls == []                                    # before the open
    await at((2026, 12, 16), 9, 31)
    await at((2026, 12, 16), 9, 33)                       # same 09:30 slot
    assert len(calls) == 1
    await at((2026, 12, 16), 9, 35)
    assert len(calls) == 2
    await at((2026, 12, 16), 15, 59)
    assert len(calls) == 3
    await at((2026, 12, 16), 16, 0)                       # after the close
    assert len(calls) == 3
    await at((2026, 12, 24), 13, 5)                       # Christmas Eve early close (13:00)
    assert len(calls) == 3
    await at((2026, 12, 24), 12, 55)
    assert len(calls) == 4
    await at((2026, 12, 19), 10, 0)                       # Saturday
    assert len(calls) == 4


async def test_halt_refresh_never_delays_the_poll(monkeypatch):
    """A hung halts feed must not block _poll_and_run (09:35 CANDIDATES chain)."""
    import asyncio
    import threading

    release = threading.Event()
    started = threading.Event()

    def slow_refresh(self):
        started.set()
        release.wait(5)
        return {"created": False, "unchanged": True}

    monkeypatch.setattr(DeterministicSkillRunner, "run_eligibility_halt_refresh", slow_refresh)
    monkeypatch.setattr(runner_mod.state(), "last_eligibility_halt_slot", None)
    monkeypatch.setattr(runner_mod.state(), "halt_refresh_task", None)
    _FixedDT.fixed = datetime(2026, 12, 16, 9, 35, tzinfo=ET)
    monkeypatch.setattr(runner_mod, "datetime", _FixedDT)
    monkeypatch.setattr(runner_mod, "session_date_et", lambda: ELIG_SESSION)

    async def _noop(*a, **k):
        return None
    for fn in ("_auto_import_if_needed", "_run_premarket_scan_if_needed",
               "_run_premarket_regime_if_needed", "_run_event_calendar_if_needed"):
        monkeypatch.setattr(runner_mod, fn, _noop)
    listed = []

    async def _list(*a, **k):
        listed.append(1)
        return []
    monkeypatch.setattr(runner_mod, "_list_candidate_snapshots", _list)

    try:
        await asyncio.wait_for(runner_mod._poll_and_run(), timeout=1.0)
        assert listed == [1]                                   # CANDIDATES polled while re-check hangs
        task = runner_mod.state().halt_refresh_task
        assert task is not None and not task.done()
        assert await asyncio.to_thread(started.wait, 2)
        # Next poll: still in flight → no second re-check, poll still not blocked
        await asyncio.wait_for(runner_mod._poll_and_run(), timeout=1.0)
        assert runner_mod.state().halt_refresh_task is task and listed == [1, 1]
    finally:
        release.set()
    await asyncio.wait_for(task, timeout=5)
    assert runner_mod.state().last_eligibility_halt_slot == f"{ELIG_SESSION}:09:35"


def test_halt_lift_is_debounced_new_halt_is_not(client):
    from alt_agi.pipeline import deterministic as det  # noqa: PLC0415
    det._PENDING_HALT_LIFTS.clear()
    _post_scan(client, f"premarket-scan-{ELIG_SESSION}", ROWS)
    runner = _elig_runner(client)
    first_id = runner.run_eligibility(providers=fixture_providers())["intelligence_id"]

    def status(sym):
        return {s["symbol"]: s for s in _current_elig(client)["eligibility"]["symbols"]}[sym]

    lifted = fixture_providers(halts=_halts(drop={"MGN"}))           # MGN halt gone from the feed
    # Slot 1: lift seen once → not published
    r1 = runner.run_eligibility_halt_refresh(providers=lifted)
    assert r1["created"] is False and r1["pending_lifts"] == {"MGN": 1}
    assert _current_elig(client)["intelligence_id"] == first_id
    # Slot 2: flaps back to HALTED → pending reset, nothing published
    r2 = runner.run_eligibility_halt_refresh(providers=fixture_providers(halts=_halts()))
    assert r2["created"] is False and "pending_lifts" not in r2
    # Slots 3 + 4: lift held for 2 consecutive slots → published
    assert runner.run_eligibility_halt_refresh(providers=lifted)["created"] is False
    r4 = runner.run_eligibility_halt_refresh(providers=lifted)
    assert r4["created"] is True and r4["halt_changes"] == {"MGN": ["HALTED", "NOT_HALTED"]}
    assert status("MGN")["halt_status"] == "NOT_HALTED" and status("MGN")["eligible"] is True
    assert det._PENDING_HALT_LIFTS[ELIG_SESSION] == {}

    # A new halt publishes immediately; a lift pending at the same time is carried forward HALTED
    new_halt = {"symbol": "JBL", "market": "NYSE", "reason_code": "LUDP",
                "halted_at": datetime.now(timezone.utc).isoformat(), "resumption_trade_at": None}
    mgn_again = {"symbol": "MGN", "market": "NASDAQ", "reason_code": "LUDP",
                 "halted_at": datetime.now(timezone.utc).isoformat(), "resumption_trade_at": None}
    r5 = runner.run_eligibility_halt_refresh(
        providers=fixture_providers(halts=_halts(drop={"MGN"}, extra=[mgn_again])))
    assert r5["created"] is True and r5["halt_changes"] == {"MGN": ["NOT_HALTED", "HALTED"]}
    r6 = runner.run_eligibility_halt_refresh(
        providers=fixture_providers(halts=_halts(drop={"MGN"}, extra=[new_halt])))
    assert r6["created"] is True and r6["halt_changes"] == {"JBL": ["NOT_HALTED", "HALTED"]}
    assert status("JBL")["halt_status"] == "HALTED"
    assert status("MGN")["halt_status"] == "HALTED"                  # lift still pending (1 slot)
    body = _current_elig(client)["eligibility"]
    assert body["ineligible_count"] == sum(1 for s in body["symbols"] if not s["eligible"])
    det._PENDING_HALT_LIFTS.clear()


# ── 4. session ranking freshness ──────────────────────────────────────────────

def test_session_ranking_missing_without_candidates_snapshot():
    def check(now_hm, intel):
        res = evaluate(ELIG_SESSION, datetime(2026, 12, 16, *now_hm, tzinfo=ET), intel, [])
        return {c["check"]: c for c in res["checks"]}

    by = check((9, 44), [])
    assert by["ranking_session"]["status"] == "PENDING" and by["ranking"]["status"] == "NOT_EXPECTED"
    by = check((9, 46), [])
    assert by["ranking_session"]["status"] == "MISSING" and by["ranking_session"]["deadline_et"] == "09:45"

    def rank(hh, mm):
        return {"intelligence_id": "r", "typed_output_type": "CandidateRanking", "status": "COMPLETE",
                "recorded_ts": datetime(2026, 12, 16, hh, mm, tzinfo=ET).timestamp(), "scan_slot": None,
                "candidate_snapshot_id": "s", "candidate_content_digest": "d",
                "environment": "paper", "strategy_id": "ALT-ORB-01", "model_id": "deterministic"}
    assert check((9, 50), [rank(9, 40)])["ranking_session"]["status"] == "OK"
    agent_rank = {**rank(9, 40), "model_id": "agent:hermes-agent"}
    assert check((9, 50), [agent_rank])["ranking_session"]["status"] == "MISSING"
    assert check((9, 55), [rank(9, 50)])["ranking_session"]["status"] == "LATE"


def test_session_ranking_alert_rule_present():
    import yaml  # noqa: PLC0415
    path = os.path.join(os.path.dirname(__file__), "..", "..", "deploy", "alerts", "alt-agi.rules.yml")
    with open(path) as fh:
        rules = [r for g in yaml.safe_load(fh)["groups"] for r in g["rules"]]
    rule = next(r for r in rules if r.get("alert") == "AltAgiSessionRankingMissing")
    assert 'altagi_expected_record_missing{type="ranking_session"} == 1' in rule["expr"]
    assert "altagi_trading_session_today == 1" in rule["expr"]


# ── 5. empty account_ref ──────────────────────────────────────────────────────

def test_trade_outcome_with_empty_account_ref_gets_clear_422(client):
    now = datetime.now(timezone.utc).isoformat()
    resp = client.post("/v1/snapshots", json={
        "snapshot_id": "to-empty-acct", "snapshot_type": "TRADE_OUTCOME", "quality": "COMPLETE",
        "observed_at": now, "available_at": now, "payload": {"session_date": ELIG_SESSION},
        "context": {"installation_id": "w", "environment": "paper", "account_ref": "",
                    "strategy_id": "ALT-ORB-01", "strategy_version": "1", "config_digest": "c",
                    "data_feed": "iex", "source_type": "PAPER_ACTUAL", "session_date": ELIG_SESSION},
    })
    assert resp.status_code == 422
    errors = resp.json()["detail"]["errors"]
    assert len(errors) == 1
    assert errors[0].startswith("context.account_ref required: must be a non-empty string, got ''")
    assert "TRADE_OUTCOME" in errors[0]


async def test_halt_refresh_timeout_frees_the_slot(monkeypatch):
    """A hung halts feed times out, the executor is replaced, and the next slot can run."""
    import threading

    from alt_agi.pipeline import runner as r

    release = threading.Event()

    class _Hung:
        def __init__(self, **_kw):
            pass

        def run_eligibility_halt_refresh(self):
            release.wait(5)
            return {"created": False}

    monkeypatch.setattr(r, "DeterministicSkillRunner", _Hung)
    monkeypatch.setattr(r, "HALT_REFRESH_TIMEOUT_SECONDS", 0.2)
    first = r._get_halt_executor()
    await r._eligibility_halt_refresh_job("2026-12-17", "http://x", "t", "10:00")
    assert r._get_halt_executor() is not first      # stale executor abandoned
    release.set()
