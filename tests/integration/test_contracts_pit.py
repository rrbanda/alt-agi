"""Contract gaps, strategy-neutral market-wide records, and point-in-time (known_at) reads.

Point-in-time tests pin the server clock (recorded_at / quarantined_at) so every
assertion is about exact values, not ordering luck.
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")
os.environ.setdefault("ALT_AGI_API_TOKEN", "")

from alt_agi import events as event_bus  # noqa: E402
from alt_agi.contracts.core import (  # noqa: E402
    MARKET_WIDE_STRATEGY_ID, ExecutionAnalysis, UniversePayload,
)
from alt_agi.contracts.export_schemas import CONTRACTS_DIR, verify_drift  # noqa: E402
from alt_agi.main import app  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402

STRAT = "ALT-ORB-01"
SESSION = "2026-12-16"
T0 = datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc)   # 08:00 ET


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _ctx(source_type="PUBLIC_OBSERVATION", environment="public", strategy_id=STRAT, **extra):
    return {"installation_id": "it", "environment": environment, "account_ref": "acct",
            "strategy_id": strategy_id, "strategy_version": "1.0.0", "config_digest": "cd",
            "data_feed": "public", "source_type": source_type, "session_date": SESSION, **extra}


REGIME = {"direction": "BULLISH", "structure": "TRENDING", "volatility": "NORMAL",
          "methodology_id": "m", "methodology_version": "1", "observation_window_days": 10,
          "quantitative_features": {}, "evidence_ids": []}


def _intel(iid, *, ctx=None, typed_output_type="MarketRegimeAssessment", typed_output=None,
           as_of=T0, valid_until=None, skill="market-regime", **over):
    body = {
        "intelligence_id": iid, "producer_run_id": "run", "skill_name": skill,
        "skill_version": "1", "model_id": "deterministic", "context": ctx or _ctx(),
        "input_snapshot_ids": [], "as_of": _iso(as_of),
        "valid_until": _iso(valid_until or datetime(2099, 1, 1, tzinfo=timezone.utc)),
        "status": "COMPLETE", "evidence": [], "findings": [], "metrics": {},
        "typed_output_type": typed_output_type,
        "typed_output": typed_output if typed_output is not None else dict(REGIME),
        "summary": "s",
    }
    body.update(over)
    return body


class Clock:
    """Pins server-assigned timestamps (recorded_at, quarantined_at)."""
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self) -> datetime:
        return self.t


@pytest_asyncio.fixture
async def client():
    db = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    db.close()


@pytest_asyncio.fixture
async def clock():
    c = Clock(T0)
    with patch("alt_agi.storage.duckdb_repositories._now_utc", c), \
         patch("alt_agi.api.quarantine._now_utc", c):
        yield c


def _ids(resp):
    return [i.get("intelligence_id") or i.get("snapshot_id") for i in resp.json()["items"]]


# ═══ 1. Contract gaps ═════════════════════════════════════════════════════════

async def test_execution_analysis_from_analytics_output_is_publishable(client):
    orders = [
        {"order_id": "o1", "symbol": "NVDA", "side": "buy", "status": "filled",
         "requested_qty": "100", "filled_qty": "100", "reference_price": "100.00",
         "fill_price": "100.10", "submitted_at": "2026-12-16T14:45:00Z",
         "filled_at": "2026-12-16T14:45:02Z"},
        {"order_id": "o2", "symbol": "AMD", "side": "buy", "status": "partially_filled",
         "requested_qty": "200", "filled_qty": "50", "reference_price": "50.00",
         "fill_price": "50.15", "submitted_at": "2026-12-16T14:46:00Z",
         "filled_at": "2026-12-16T14:46:06Z"},
        {"order_id": "o3", "symbol": "TSLA", "side": "sell", "status": "rejected",
         "requested_qty": "10", "filled_qty": "0"},
    ]
    m = (await client.post("/v1/analytics/execution", json={"orders": orders})).json()
    assert (m["total_orders"], m["filled"], m["partially_filled"], m["rejected"]) == (3, 1, 1, 1)
    assert float(m["avg_adverse_slippage_bps"]) == 20.0          # (10 + 30) / 2
    assert float(m["max_adverse_slippage_bps"]) == 30.0
    assert float(m["mean_latency_seconds"]) == 4.0               # (2 + 6) / 2
    assert float(m["max_latency_seconds"]) == 6.0
    assert m["no_trade"] is False
    rows = {r["symbol"]: r for r in m["orders"]}
    assert rows["AMD"]["outcome"] == "PARTIALLY_FILLED" and float(rows["AMD"]["fill_ratio"]) == 0.25
    assert rows["TSLA"]["slippage_bps"] is None and rows["TSLA"]["latency_seconds"] is None

    typed = {**m, "session_date": SESSION, "evidence_ids": ["ev-exec"]}
    parsed = ExecutionAnalysis.model_validate(typed)
    assert parsed.orders[0].slippage_bps == 10 and parsed.total_orders == 3

    body = _intel("exec-1", ctx=_ctx("PAPER_ACTUAL", "paper"), skill="execution-analysis",
                  typed_output_type="ExecutionAnalysis", typed_output=typed)
    r = await client.post("/v1/intelligence", json=body)
    assert r.status_code == 201, r.text
    stored = (await client.get("/v1/intelligence/exec-1")).json()
    assert stored["typed_output_type"] == "ExecutionAnalysis"
    assert float(stored["typed_output"]["max_adverse_slippage_bps"]) == 30.0


async def test_execution_analysis_no_trade_and_invalid_counts(client):
    m = (await client.post("/v1/analytics/execution", json={"orders": []})).json()
    assert m["no_trade"] is True and m["orders"] == [] and m["total_orders"] == 0
    ok = _intel("exec-empty", ctx=_ctx("PAPER_ACTUAL", "paper"), skill="execution-analysis",
                typed_output_type="ExecutionAnalysis", typed_output={**m, "evidence_ids": []})
    assert (await client.post("/v1/intelligence", json=ok)).status_code == 201

    bad = _intel("exec-bad", ctx=_ctx("PAPER_ACTUAL", "paper"), skill="execution-analysis",
                 typed_output_type="ExecutionAnalysis",
                 typed_output={"total_orders": 1, "filled": 2})
    r = await client.post("/v1/intelligence", json=bad)
    assert r.status_code == 422
    assert "ExecutionAnalysis" in json.dumps(r.json())


async def test_universe_snapshot_accepted_with_backend_payload(client):
    payload = {  # exact shape of alt-backend intelligence-export /universe
        "symbols": [
            {"symbol": "NVDA", "asset_id": "a1", "atr14": "4.12", "adv20": "51000000",
             "prior_close": "140.5", "rank": 1, "source": "scan", "added_at": "2026-12-16T13:55:00+00:00"},
            {"symbol": "SPY", "asset_id": "a2", "atr14": None, "adv20": None, "prior_close": None,
             "rank": 2, "source": "etf_floor", "added_at": None},
        ],
        "total": 2, "by_source": {"scan": 1, "adv_fallback": 0, "etf_floor": 1},
    }
    parsed = UniversePayload.model_validate(payload)
    assert [s.source for s in parsed.symbols] == ["scan", "etf_floor"]
    assert str(parsed.symbols[0].atr14) == "4.12"

    snap = {"snapshot_id": "UNIVERSE-s1", "snapshot_type": "UNIVERSE",
            "context": _ctx("PAPER_ACTUAL", "paper", data_feed="iex"),
            "source_ref": "orb_sessions/s1/universe", "content_digest": "UNIVERSE-s1",
            "observed_at": "2026-12-16T14:00:00Z", "available_at": "2026-12-16T14:00:00Z",
            "quality": "COMPLETE", "payload": payload, "limitations": []}
    r = await client.post("/v1/snapshots", json=snap)
    assert r.status_code == 201, r.text
    listed = await client.get("/v1/snapshots", params={"snapshot_type": "UNIVERSE", "environment": "paper"})
    assert _ids(listed) == ["UNIVERSE-s1"]
    assert listed.json()["items"][0]["payload"]["by_source"]["etf_floor"] == 1


async def test_ranking_tier_is_declared_and_enforced(client):
    def ranking(tier):
        entry = {"symbol": "NVDA", "baseline_rank": 1, "contextual_rank": 1,
                 "feature_contributions": {}, "evidence_ids": []}
        if tier is not None:
            entry["tier"] = tier
        return {"candidate_snapshot_id": "snap-x", "candidate_content_digest": "d",
                "ranking_method_id": "m", "ranking_method_version": "1",
                "feature_definition_version": "1", "completeness": "COMPLETE", "rankings": [entry]}

    for iid, tier, code in [("rk-a", "approved", 201), ("rk-d", "doubtful", 201),
                            ("rk-none", None, 201), ("rk-bad", "maybe", 422)]:
        body = _intel(iid, ctx=_ctx("PAPER_ACTUAL", "paper"), skill="opportunity-ranking",
                      typed_output_type="CandidateRanking", typed_output=ranking(tier))
        assert (await client.post("/v1/intelligence", json=body)).status_code == code, iid
    stored = (await client.get("/v1/intelligence/rk-d")).json()
    assert stored["typed_output"]["rankings"][0]["tier"] == "doubtful"


def test_exported_contracts_declare_new_fields():
    assert verify_drift()
    index = json.loads((CONTRACTS_DIR / "index.json").read_text())
    assert "execution_analysis" in index["schemas"]
    ranking = json.loads((CONTRACTS_DIR / "candidate_ranking.json").read_text())
    tier = ranking["$defs"]["RankingEntry"]["properties"]["tier"]
    assert {"enum": ["approved", "doubtful"], "type": "string"} in tier["anyOf"]
    snap = json.loads((CONTRACTS_DIR / "source_snapshot.json").read_text())
    assert "UNIVERSE" in snap["$defs"]["SnapshotType"]["enum"]


# ═══ 2. Market-wide public records are strategy-neutral ═══════════════════════

async def test_market_regime_shared_across_strategies_without_409(client):
    body = _intel("market-regime-2026-12-16")
    r1 = await client.post("/v1/intelligence", json=body)
    assert r1.status_code == 201 and r1.json()["created"] is True
    # A second strategy's run producing the same regime is an idempotent replay, not a 409.
    other = _intel("market-regime-2026-12-16", ctx=_ctx(strategy_id="ALT-ORB-02"))
    r2 = await client.post("/v1/intelligence", json=other)
    assert r2.status_code == 201 and r2.json()["created"] is False
    assert r2.json()["record"]["context"]["strategy_id"] == MARKET_WIDE_STRATEGY_ID

    # The ORB worker's exact query (strategy_id=ALT-ORB-01&environment=paper) still finds it,
    # and so does any other strategy.
    for strat in ("ALT-ORB-01", "ALT-ORB-02", MARKET_WIDE_STRATEGY_ID):
        r = await client.get("/v1/intelligence", params={
            "typed_output_type": "MarketRegimeAssessment", "strategy_id": strat,
            "environment": "paper", "exclude_expired": "true", "exclude_fixtures": "true", "limit": 1})
        assert _ids(r) == ["market-regime-2026-12-16"], strat


async def test_agent_regime_supersedes_market_wide_record(client):
    assert (await client.post("/v1/intelligence", json=_intel("mr-det"))).status_code == 201
    agent = _intel("mr-agent", supersedes_id="mr-det", model_id="hermes")
    r = await client.post("/v1/intelligence", json=agent)   # agent stamps its own strategy
    assert r.status_code == 201, r.text
    got = await client.get("/v1/intelligence", params={
        "typed_output_type": "MarketRegimeAssessment", "strategy_id": STRAT, "environment": "paper"})
    assert _ids(got) == ["mr-agent"]


async def test_strategy_specific_and_account_records_stay_scoped(client):
    cat = {"catalysts": []}
    bodies = [
        _intel("cat-1", typed_output_type="CatalystAssessment", typed_output=cat, skill="catalyst-research"),
        _intel("paper-regime", ctx=_ctx("PAPER_ACTUAL", "paper")),
    ]
    for b in bodies:
        assert (await client.post("/v1/intelligence", json=b)).status_code == 201
    assert (await client.get("/v1/intelligence/cat-1")).json()["context"]["strategy_id"] == STRAT
    assert (await client.get("/v1/intelligence/paper-regime")).json()["context"]["strategy_id"] == STRAT
    r = await client.get("/v1/intelligence", params={"strategy_id": "ALT-ORB-02", "environment": "paper"})
    assert _ids(r) == []
    r = await client.get("/v1/intelligence", params={"strategy_id": STRAT, "environment": "paper"})
    assert sorted(_ids(r)) == ["cat-1", "paper-regime"]


async def test_market_wide_records_in_history_coverage_and_sse(client):
    since = event_bus.history_since(0, None, None)
    last_id = since[-1]["id"] if since else 0
    assert (await client.post("/v1/intelligence", json=_intel("mr-h"))).status_code == 201
    h = await client.get("/v1/intelligence/history", params={"strategy_id": "ALT-ORB-02"})
    assert _ids(h) == ["mr-h"]
    cov = (await client.get("/v1/intelligence/skill-coverage", params={"strategy_id": "ALT-ORB-02"})).json()
    assert [(s["skill_name"], s["record_count"]) for s in cov["skills"]] == [("market-regime", 1)]
    # Broadcast to every strategy's SSE subscribers.
    evs = [e for e in event_bus.history_since(last_id, "ALT-ORB-02", None)
           if e["type"] == "intelligence_published"]
    assert [e["data"]["intelligence_id"] for e in evs] == ["mr-h"]


# ═══ 3. Point-in-time (known_at) reads ════════════════════════════════════════

async def test_known_at_supersession_replays_what_was_current(client, clock):
    t1, t2 = T0, T0 + timedelta(minutes=30)
    clock.t = t1
    assert (await client.post("/v1/intelligence", json=_intel("A"))).status_code == 201
    clock.t = t2
    assert (await client.post("/v1/intelligence", json=_intel("B", supersedes_id="A"))).status_code == 201

    async def ids_at(known_at):
        params = {"typed_output_type": "MarketRegimeAssessment", "strategy_id": STRAT,
                  "environment": "paper"}
        if known_at:
            params["known_at"] = _iso(known_at)
        return _ids(await client.get("/v1/intelligence", params=params))

    assert await ids_at(t1 - timedelta(seconds=1)) == []                 # nothing recorded yet
    assert await ids_at(t1) == ["A"]                                     # recorded_at <= known_at
    assert await ids_at(t1 + timedelta(minutes=10)) == ["A"]             # B not yet known
    assert await ids_at(t2) == ["B"]
    assert await ids_at(None) == ["B"]                                   # default unchanged
    r = await client.get("/v1/intelligence", params={"known_at": _iso(t1 + timedelta(minutes=10)),
                                                     "environment": "paper"})
    assert r.json()["known_at"] == "2026-12-16T13:10:00+00:00"


async def test_known_at_evaluates_expiry_at_known_at(client, clock):
    """A record that has since expired is visible at a known_at before its expiry."""
    e0 = datetime(2026, 1, 5, 13, 0, tzinfo=timezone.utc)   # long expired in real time
    clock.t = e0
    body = _intel("expired-now", as_of=e0, valid_until=e0 + timedelta(hours=4))
    assert (await client.post("/v1/intelligence", json=body)).status_code == 201
    base = {"strategy_id": STRAT, "environment": "paper"}
    assert _ids(await client.get("/v1/intelligence", params=base)) == []   # expired as of now
    at = await client.get("/v1/intelligence", params={**base, "known_at": _iso(e0 + timedelta(hours=1))})
    assert _ids(at) == ["expired-now"]
    after = await client.get("/v1/intelligence", params={**base, "known_at": _iso(e0 + timedelta(hours=4))})
    assert _ids(after) == []                                               # valid_until > known_at is strict


async def test_known_at_quarantine_applies_only_after_it_was_logged(client, clock):
    clock.t = T0
    snap = {"snapshot_id": "snap-q", "snapshot_type": "CANDIDATES",
            "context": _ctx("PAPER_ACTUAL", "paper"), "source_ref": "it",
            "observed_at": _iso(T0), "available_at": _iso(T0), "quality": "COMPLETE",
            "payload": {"candidates": []}}
    assert (await client.post("/v1/snapshots", json=snap)).status_code == 201
    rank = _intel("rk-q", ctx=_ctx("PAPER_ACTUAL", "paper"), skill="opportunity-ranking",
                  typed_output_type="", typed_output={}, input_snapshot_ids=["snap-q"])
    assert (await client.post("/v1/intelligence", json=rank)).status_code == 201
    tq = T0 + timedelta(hours=1)
    clock.t = tq
    r = await client.post("/v1/quarantine/snapshots/snap-q", json={"reason": "mislabeled"})
    assert r.json()["cascaded_intelligence_ids"] == ["rk-q"]

    before, after = _iso(tq - timedelta(minutes=1)), _iso(tq)
    p = {"strategy_id": STRAT, "environment": "paper"}
    assert _ids(await client.get("/v1/intelligence", params=p)) == []
    bi = await client.get("/v1/intelligence", params={**p, "known_at": before})
    assert _ids(bi) == ["rk-q"]
    assert bi.json()["items"][0]["context"]["source_type"] == "PAPER_ACTUAL"  # as it was then
    assert _ids(await client.get("/v1/intelligence", params={**p, "known_at": after})) == []
    # snapshots and history follow the same rule
    sp = {"environment": "paper", "snapshot_type": "CANDIDATES"}
    assert _ids(await client.get("/v1/snapshots", params=sp)) == []
    assert _ids(await client.get("/v1/snapshots", params={**sp, "known_at": before})) == ["snap-q"]
    assert _ids(await client.get("/v1/snapshots", params={**sp, "known_at": after})) == []
    assert _ids(await client.get("/v1/intelligence/history", params={**p, "known_at": before})) == ["rk-q"]
    assert _ids(await client.get("/v1/intelligence/history", params={**p, "known_at": after})) == []


async def test_known_at_on_history_export_and_snapshots_filters_recorded_at(client, clock):
    for i, minutes in enumerate((0, 20, 40)):
        clock.t = T0 + timedelta(minutes=minutes)
        b = _intel(f"h{i}", ctx=_ctx("PAPER_ACTUAL", "paper"))
        assert (await client.post("/v1/intelligence", json=b)).status_code == 201
        s = {"snapshot_id": f"s{i}", "snapshot_type": "MARKET", "context": _ctx("PAPER_ACTUAL", "paper"),
             "source_ref": "it", "observed_at": _iso(clock.t), "available_at": _iso(clock.t),
             "quality": "COMPLETE", "payload": {}}
        assert (await client.post("/v1/snapshots", json=s)).status_code == 201
    k = _iso(T0 + timedelta(minutes=25))
    p = {"strategy_id": STRAT, "environment": "paper"}
    assert _ids(await client.get("/v1/intelligence/history", params={**p, "known_at": k})) == ["h1", "h0"]
    assert _ids(await client.get("/v1/intelligence/history", params=p)) == ["h2", "h1", "h0"]
    exp = await client.get("/v1/intelligence/export", params={**p, "format": "json", "known_at": k})
    assert _ids(exp) == ["h1", "h0"]
    snaps = await client.get("/v1/snapshots", params={"environment": "paper", "known_at": k})
    assert _ids(snaps) == ["s1", "s0"] and snaps.json()["known_at"] == "2026-12-16T13:25:00+00:00"


async def test_known_at_premarket_scan_replays_worker_view(client, clock):
    scan = lambda sym: {"session_date": SESSION, "scan_time": _iso(T0), "total_scanned": 1,  # noqa: E731
                        "candidates": [{"symbol": sym, "close": 10.0, "gap_pct": 5.0, "rank": 1,
                                        "static_eligible": True}]}
    clock.t = T0                                                    # 08:00 ET early scan
    early = _intel("premarket-scan-2026-12-16", skill="premarket-scan",
                   typed_output_type="PremktScanResult", typed_output=scan("EARLY"))
    assert (await client.post("/v1/intelligence", json=early)).status_code == 201
    clock.t = T0 + timedelta(hours=1, minutes=20)                   # 09:20 ET late refresh
    late = _intel("premarket-scan-2026-12-16-r1", skill="premarket-scan",
                  typed_output_type="PremktScanResult", typed_output=scan("LATE"),
                  supersedes_id="premarket-scan-2026-12-16")
    assert (await client.post("/v1/intelligence", json=late)).status_code == 201

    async def syms(**params):
        r = await client.get("/v1/premarket-scan", params=params)
        return [c["symbol"] for c in r.json()["candidates"]]

    assert await syms(session_date=SESSION) == ["LATE"]             # worker's exact query
    assert await syms(session_date=SESSION, known_at="2026-12-16T13:55:00Z") == ["EARLY"]
    assert await syms(known_at="2026-12-16T14:25:00Z") == ["LATE"]  # session from known_at (ET)
    r = await client.get("/v1/premarket-scan", params={"known_at": "2026-12-16T12:00:00Z"})
    assert r.json()["available"] is False and r.json()["session_date"] == SESSION


async def test_known_at_validation(client):
    for bad in ("yesterday", "2026-12-16T13:00:00"):
        for path in ("/v1/intelligence", "/v1/intelligence/history", "/v1/snapshots", "/v1/premarket-scan"):
            r = await client.get(path, params={"known_at": bad})
            assert r.status_code == 422, (path, bad)
