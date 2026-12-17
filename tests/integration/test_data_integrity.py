"""Data-integrity regression tests: idempotency, isolation, supersession, validation.

Each test pins a defect that existed at 157262e and asserts concrete values.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")
os.environ.setdefault("ALT_AGI_API_TOKEN", "")

from alt_agi.main import app  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402

STRAT = "ALT-ORB-01"
# The ET trading date, as /v1/session/today uses — not the UTC calendar date (which
# rolls over at 19:00/20:00 ET and made these tests fail every evening).
from alt_agi.market_calendar import session_date_et as _session_date_et  # noqa: E402

TODAY_UTC = _session_date_et()


def _now(delta_s: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_s)).isoformat()


def _ctx(source_type: str, environment: str, strategy_id: str = STRAT, **extra) -> dict:
    return {
        "installation_id": "it", "environment": environment, "account_ref": "acct",
        "strategy_id": strategy_id, "strategy_version": "1.0.0", "config_digest": "cd",
        "data_feed": "iex", "source_type": source_type, **extra,
    }


REGIME = {
    "direction": "BULLISH", "structure": "TRENDING", "volatility": "NORMAL",
    "methodology_id": "m", "methodology_version": "1", "observation_window_days": 10,
    "quantitative_features": {}, "evidence_ids": [],
}


def _intel(intel_id: str, source_type: str = "PAPER_ACTUAL", environment: str = "paper", **over) -> dict:
    body = {
        "intelligence_id": intel_id,
        "producer_run_id": "run-1",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": _ctx(source_type, environment, session_date=TODAY_UTC),
        "input_snapshot_ids": [],
        "as_of": "2026-12-16T13:00:00Z",
        "valid_until": (datetime.now(timezone.utc) + timedelta(hours=6)).isoformat(),
        "status": "COMPLETE",
        "evidence": [],
        "findings": [{"finding": "f", "evidence_ids": []}],
        "metrics": {"x": 1.5},
        "typed_output_type": "MarketRegimeAssessment",
        "typed_output": dict(REGIME),
        "summary": "s",
    }
    body.update(over)
    return body


def _snap(snap_id: str, source_type: str = "PAPER_ACTUAL", environment: str = "paper",
          snapshot_type: str = "CANDIDATES", **over) -> dict:
    body = {
        "snapshot_id": snap_id,
        "snapshot_type": snapshot_type,
        "context": _ctx(source_type, environment, session_date=TODAY_UTC),
        "source_ref": "it",
        "observed_at": "2026-12-16T14:35:00Z",
        "available_at": "2026-12-16T14:35:00Z",
        "quality": "COMPLETE",
        "payload": {"candidates": [{"symbol": "NVDA"}]},
    }
    body.update(over)
    return body


@pytest_asyncio.fixture
async def client():
    db = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    db.close()


async def _post(client, body, path="/v1/intelligence"):
    return await client.post(path, json=body)


def _ids(resp) -> list[str]:
    return [i.get("intelligence_id") or i.get("snapshot_id") for i in resp.json()["items"]]


# ── 1. Intelligence idempotency covers content ───────────────────────────────

async def test_intelligence_replay_identical_is_idempotent_across_timestamp_spellings(client):
    body = _intel("idem-1")
    r1 = await _post(client, body)
    assert r1.status_code == 201 and r1.json()["created"] is True
    replay = {**body, "as_of": "2026-12-16T13:00:00+00:00"}  # Z vs +00:00
    r2 = await _post(client, replay)
    assert r2.status_code == 201
    assert r2.json()["created"] is False


@pytest.mark.parametrize("change", [
    {"typed_output": {**REGIME, "direction": "BEARISH"}},
    {"evidence": [{"evidence_id": "e1", "source": "s", "source_reference": "r",
                   "observed_at": "2026-12-16T12:00:00Z", "available_at": "2026-12-16T12:00:00Z",
                   "description": "d"}]},
    {"metrics": {"x": 2.5}},
    {"summary": "different"},
    {"producer_run_id": "run-2"},
])
async def test_intelligence_replay_with_changed_content_is_409(client, change):
    body = _intel("idem-2")
    assert (await _post(client, body)).status_code == 201
    r = await _post(client, {**body, **change})
    assert r.status_code == 409
    assert "different content" in r.json()["detail"]
    assert "producer_run_id" not in r.json()["detail"]
    stored = (await client.get("/v1/intelligence/idem-2")).json()
    assert stored["typed_output"]["direction"] == "BULLISH"
    assert stored["metrics"] == {"x": 1.5}


async def test_intelligence_replay_with_changed_environment_is_409(client):
    body = _intel("idem-3", source_type="PUBLIC_OBSERVATION", environment="paper")
    assert (await _post(client, body)).status_code == 201
    moved = _intel("idem-3", source_type="PUBLIC_OBSERVATION", environment="live")
    r = await _post(client, moved)
    assert r.status_code == 409
    assert (await client.get("/v1/intelligence/idem-3")).json()["context"]["environment"] == "paper"


# ── 2. Snapshot digest computed server-side ──────────────────────────────────

async def test_snapshot_without_client_digest_gets_server_digest_and_replays(client):
    body = _snap("snap-d1")
    r1 = await _post(client, body, "/v1/snapshots")
    assert r1.status_code == 201
    digest = r1.json()["canonical_digest"]
    assert len(digest) == 64 and r1.json()["content_digest"] == digest
    r2 = await _post(client, body, "/v1/snapshots")
    assert r2.json()["created"] is False
    r3 = await _post(client, {**body, "payload": {"candidates": []}}, "/v1/snapshots")
    assert r3.status_code == 409  # was 'exists' when both digests defaulted to ""


async def test_snapshot_client_digest_preserved_but_not_trusted(client):
    body = _snap("snap-d2", content_digest="backend-candidate-digest")
    r1 = await _post(client, body, "/v1/snapshots")
    assert r1.status_code == 201
    assert r1.json()["content_digest"] == "backend-candidate-digest"
    assert r1.json()["canonical_digest"] != "backend-candidate-digest"
    # Different producer digest with otherwise identical content is a conflict too
    r2 = await _post(client, {**body, "content_digest": "other"}, "/v1/snapshots")
    assert r2.status_code == 409


# ── 3. Environment isolation ─────────────────────────────────────────────────

async def _seed_isolation(client):
    for iid, st, env in [
        ("iso-live", "LIVE_ACTUAL", "live"),
        ("iso-paper", "PAPER_ACTUAL", "paper"),
        ("iso-public", "PUBLIC_OBSERVATION", "production"),
        ("iso-replay", "HISTORICAL_REPLAY", "paper"),
        ("iso-fixture", "SYNTHETIC_FIXTURE", "paper"),
    ]:
        r = await _post(client, _intel(iid, st, env))
        assert r.status_code == 201, r.text


async def test_list_isolation_matrix(client):
    await _seed_isolation(client)
    live = await client.get("/v1/intelligence", params={"environment": "live"})
    paper = await client.get("/v1/intelligence", params={"environment": "paper"})
    none = await client.get("/v1/intelligence")
    audit = await client.get("/v1/intelligence", params={"environment": "paper", "exclude_fixtures": "false"})
    assert sorted(_ids(live)) == ["iso-live", "iso-public"]
    assert sorted(_ids(paper)) == ["iso-paper", "iso-public"]
    assert _ids(none) == ["iso-public"]
    assert none.json()["isolation"]["public_only"] is True
    assert "fail closed" in none.json()["isolation"]["note"]
    assert sorted(_ids(audit)) == ["iso-fixture", "iso-paper", "iso-public", "iso-replay"]


async def test_history_and_export_isolation(client):
    await _seed_isolation(client)
    h_none = await client.get("/v1/intelligence/history", params={"strategy_id": STRAT})
    h_live = await client.get("/v1/intelligence/history", params={"strategy_id": STRAT, "environment": "live"})
    assert _ids(h_none) == ["iso-public"]
    assert sorted(_ids(h_live)) == ["iso-live", "iso-public"]
    e_paper = await client.get("/v1/intelligence/export",
                               params={"strategy_id": STRAT, "format": "json", "environment": "paper"})
    assert sorted(_ids(e_paper)) == ["iso-paper", "iso-public"]
    e_none = await client.get("/v1/intelligence/export", params={"strategy_id": STRAT, "format": "json"})
    assert _ids(e_none) == ["iso-public"]


@pytest.mark.parametrize("st,env", [
    ("PAPER_ACTUAL", "live"), ("LIVE_ACTUAL", "paper"), ("LIVE_ACTUAL", ""), ("PAPER_ACTUAL", "production"),
])
async def test_write_rejects_source_type_environment_mismatch(client, st, env):
    r = await _post(client, _intel("bad-env", st, env))
    assert r.status_code == 422
    assert any("requires context.environment" in e for e in r.json()["detail"]["errors"])
    r = await _post(client, _snap("bad-env-snap", st, env), "/v1/snapshots")
    assert r.status_code == 422


async def test_write_requires_source_type(client):
    body = _intel("no-st")
    body["context"] = {k: v for k, v in body["context"].items() if k != "source_type"}
    r = await _post(client, body)
    assert r.status_code == 422
    assert "Missing required field: context.source_type" in r.json()["detail"]["errors"]


async def test_snapshot_list_isolation(client):
    for sid, st, env in [("s-paper", "PAPER_ACTUAL", "paper"), ("s-live", "LIVE_ACTUAL", "live"),
                         ("s-fix", "SYNTHETIC_FIXTURE", "paper")]:
        assert (await _post(client, _snap(sid, st, env), "/v1/snapshots")).status_code == 201
    assert _ids(await client.get("/v1/snapshots", params={"environment": "paper"})) == ["s-paper"]
    assert _ids(await client.get("/v1/snapshots", params={"environment": "live"})) == ["s-live"]
    assert _ids(await client.get("/v1/snapshots")) == []


async def test_premarket_scan_is_public_only_and_market_wide(client):
    """The scan is market-wide: stamped __market__ and returned for any strategy_id;
    a fixture scan is never served."""
    scan = {"session_date": TODAY_UTC, "scan_time": _now(),
            "candidates": [{"symbol": "PLAY", "close": 6.0, "gap_pct": 7.0, "rank": 1, "static_eligible": True}],
            "total_scanned": 1}
    for iid, st, env, strat in [("pm-public", "PUBLIC_OBSERVATION", "production", STRAT),
                                ("pm-fixture", "SYNTHETIC_FIXTURE", "paper", STRAT),
                                ("pm-other", "PUBLIC_OBSERVATION", "production", "OTHER-01")]:
        body = _intel(iid, st, env, skill_name="premarket-scan", typed_output_type="PremktScanResult",
                      typed_output=scan)
        body["context"]["strategy_id"] = strat
        body["context"]["session_date"] = "2026-12-16"
        assert (await _post(client, body)).status_code == 201
    for iid in ("pm-public", "pm-other"):
        stored = (await client.get(f"/v1/intelligence/{iid}")).json()
        assert stored["context"]["strategy_id"] == "__market__"
    assert (await client.get("/v1/intelligence/pm-fixture")).json()["context"]["strategy_id"] == STRAT
    for strat in ("OTHER-01", "NOPE", None):
        params = {"session_date": "2026-12-16", **({"strategy_id": strat} if strat else {})}
        r = await client.get("/v1/premarket-scan", params=params)
        assert r.json()["available"] is True
        assert [c["symbol"] for c in r.json()["candidates"]] == ["PLAY"]


async def test_session_today_and_trading_ready_ignore_fixture_and_cross_env_candidates(client):
    # Only a fixture and a live CANDIDATES snapshot exist — a paper dashboard must not show either.
    assert (await _post(client, _snap("c-fix", "SYNTHETIC_FIXTURE", "paper"), "/v1/snapshots")).status_code == 201
    assert (await _post(client, _snap("c-live", "LIVE_ACTUAL", "live"), "/v1/snapshots")).status_code == 201
    r = await client.get("/v1/session/today", params={"strategy_id": STRAT, "environment": "paper"})
    assert r.json()["candidates"] == {"available": False}
    r = await client.get("/health/trading-ready", params={"strategy_id": STRAT, "environment": "paper"})
    assert r.json()["checks"]["candidates_snapshot"] == {"ok": False}
    r = await client.get("/v1/session/today", params={"strategy_id": STRAT, "environment": "live"})
    assert r.json()["candidates"]["snapshot_id"] == "c-live"


# ── 4. Supersession is scoped ────────────────────────────────────────────────

async def test_supersedes_unknown_id_rejected(client):
    r = await _post(client, _intel("sup-1", supersedes_id="does-not-exist"))
    assert r.status_code == 422
    assert "does not exist" in r.json()["detail"]["errors"][0]


@pytest.mark.parametrize("field,value", [
    ("strategy_id", "OTHER-01"), ("environment", "live"), ("skill_name", "catalyst-research"),
])
async def test_supersedes_across_scope_rejected(client, field, value):
    assert (await _post(client, _intel("sup-target"))).status_code == 201
    body = _intel("sup-2", supersedes_id="sup-target")
    if field == "skill_name":
        body["skill_name"] = value
    elif field == "environment":
        body["context"] = _ctx("LIVE_ACTUAL", "live", session_date=TODAY_UTC)
    else:
        body["context"]["strategy_id"] = value
    r = await _post(client, body)
    assert r.status_code == 422
    assert any(f"same {field}" in e for e in r.json()["detail"]["errors"])
    # target is still the operational record
    assert _ids(await client.get("/v1/intelligence", params={"environment": "paper"})) == ["sup-target"]


async def test_fixture_superseder_cannot_hide_operational_record(client):
    assert (await _post(client, _intel("op-1", "PAPER_ACTUAL", "paper"))).status_code == 201
    fx = _intel("fx-1", "SYNTHETIC_FIXTURE", "paper", supersedes_id="op-1")
    assert (await _post(client, fx)).status_code == 201
    paper = await client.get("/v1/intelligence", params={"environment": "paper"})
    assert _ids(paper) == ["op-1"]
    audit = await client.get("/v1/intelligence", params={"environment": "paper", "exclude_fixtures": "false"})
    assert sorted(_ids(audit)) == ["fx-1", "op-1"]


async def test_operational_superseder_hides_target(client):
    assert (await _post(client, _intel("v1", "PAPER_ACTUAL", "paper"))).status_code == 201
    assert (await _post(client, _intel("v2", "PAPER_ACTUAL", "paper", supersedes_id="v1"))).status_code == 201
    assert _ids(await client.get("/v1/intelligence", params={"environment": "paper"})) == ["v2"]


# ── 6. Quarantine cascades to citing intelligence ────────────────────────────

async def test_quarantining_snapshot_quarantines_citing_intelligence(client):
    assert (await _post(client, _snap("q-snap"), "/v1/snapshots")).status_code == 201
    assert (await _post(client, _intel("q-intel", input_snapshot_ids=["q-snap"]))).status_code == 201
    assert (await _post(client, _intel("q-other"))).status_code == 201
    r = await client.post("/v1/quarantine/snapshots/q-snap", json={"reason": "mislabeled test data"})
    assert r.status_code == 200
    assert r.json()["cascaded_intelligence_ids"] == ["q-intel"]
    assert _ids(await client.get("/v1/intelligence", params={"environment": "paper"})) == ["q-other"]
    stored = (await client.get("/v1/intelligence/q-intel")).json()
    assert stored["context"]["source_type"] == "QUARANTINED_FIXTURE"
    log = (await client.get("/v1/quarantine/log")).json()["items"]
    entry = next(e for e in log if e["record_id"] == "q-intel")
    assert entry["original_source_type"] == "PAPER_ACTUAL"
    assert "q-snap" in entry["quarantine_reason"]
    # New records may not cite a quarantined snapshot
    r = await _post(client, _intel("q-new", input_snapshot_ids=["q-snap"]))
    assert r.status_code == 422


# ── 8. Session dates ─────────────────────────────────────────────────────────

async def test_session_dates_uses_context_session_date_and_complete_only(client):
    b1 = _intel("sd-1")
    b1["context"]["session_date"] = "2026-12-10"   # as_of is 2026-12-16
    b2 = _intel("sd-2", status="INSUFFICIENT_DATA", typed_output=None)
    b2["context"]["session_date"] = "2026-12-11"
    b3 = _intel("sd-3", "SYNTHETIC_FIXTURE", "paper")
    b3["context"]["session_date"] = "2026-12-12"
    for b in (b1, b2, b3):
        assert (await _post(client, b)).status_code == 201, b
    r = await client.get("/v1/session/dates", params={"strategy_id": STRAT, "environment": "paper"})
    assert r.json()["dates"] == ["2026-12-10"]


# ── 11. Contract-model validation at the boundary ────────────────────────────

async def test_complete_record_with_null_typed_output_rejected(client):
    r = await _post(client, _intel("null-to", typed_output=None))
    assert r.status_code == 422
    assert "COMPLETE records require a non-null typed_output" in r.json()["detail"]["errors"]


async def test_non_finite_metric_rejected(client):
    import json
    body = _intel("nan-metric", metrics={"sharpe": float("nan")})
    r = await client.post("/v1/intelligence", content=json.dumps(body),
                          headers={"Content-Type": "application/json"})
    assert r.status_code == 422
    assert any("non-finite" in e for e in r.json()["detail"]["errors"])


async def test_string_findings_rejected(client):
    r = await _post(client, _intel("str-findings", findings=["just a string"]))
    assert r.status_code == 422
    assert any(e.startswith("findings.0") for e in r.json()["detail"]["errors"])


async def test_snapshot_naive_timestamp_rejected(client):
    r = await _post(client, _snap("naive", observed_at="2026-12-16T14:35:00",
                                  available_at="2026-12-16T14:35:00"), "/v1/snapshots")
    assert r.status_code == 422


# ── 9. Experiments ───────────────────────────────────────────────────────────

def _exp(**over):
    body = {"experiment_id": "exp-1", "hypothesis": "h", "baseline_strategy_id": STRAT,
            "created_at": "2026-12-16T10:00:00Z"}
    body.update(over)
    return body


async def test_experiment_same_id_different_content_is_409(client):
    r1 = await _post(client, _exp(), "/v1/experiments")
    assert r1.status_code == 201 and r1.json()["created"] is True
    r2 = await _post(client, _exp(created_at="2026-12-16T10:00:00+00:00"), "/v1/experiments")
    assert r2.json()["created"] is False
    r3 = await _post(client, _exp(hypothesis="other"), "/v1/experiments")
    assert r3.status_code == 409
    assert (await client.get("/v1/experiments/exp-1")).json()["spec"]["hypothesis"] == "h"


async def test_experiment_naive_created_at_rejected(client):
    r = await _post(client, _exp(created_at="2026-12-16T10:00:00"), "/v1/experiments")
    assert r.status_code == 422
    assert "timezone-aware" in r.json()["detail"]


async def test_experiment_result_validation_and_conflict(client):
    assert (await _post(client, _exp(), "/v1/experiments")).status_code == 201
    good = {"result_id": "res-1", "source_type": "HISTORICAL_REPLAY",
            "baseline_metrics": {"pnl": 1.0}, "variant_metrics": {"pnl": 2.0}}
    bad_st = await _post(client, {**good, "source_type": "MADE_UP"}, "/v1/experiments/exp-1/results")
    assert bad_st.status_code == 422
    mismatch = await _post(client, {**good, "experiment_id": "exp-2"}, "/v1/experiments/exp-1/results")
    assert mismatch.status_code == 422
    assert (await _post(client, good, "/v1/experiments/exp-1/results")).status_code == 201
    again = await _post(client, good, "/v1/experiments/exp-1/results")
    assert again.json()["created"] is False
    changed = await _post(client, {**good, "variant_metrics": {"pnl": 3.0}}, "/v1/experiments/exp-1/results")
    assert changed.status_code == 409


async def test_experiment_result_non_finite_metric_rejected(client):
    import json
    assert (await _post(client, _exp(), "/v1/experiments")).status_code == 201
    body = {"result_id": "res-nan", "source_type": "HISTORICAL_REPLAY",
            "baseline_metrics": {"pnl": float("inf")}, "variant_metrics": {}}
    r = await client.post("/v1/experiments/exp-1/results", content=json.dumps(body),
                          headers={"Content-Type": "application/json"})
    assert r.status_code == 422
