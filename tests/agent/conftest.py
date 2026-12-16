"""
Agent eval fixtures — shared server + seeding helpers for pytest agent tests.

Run with:
    uv run pytest tests/agent/ -m agent_eval -v

Skip when Hermes is unavailable:
    uv run pytest tests/agent/ -m agent_eval --ignore-glob='*hermes*'

The `agent_eval` marker is registered in pyproject.toml. Tests that call
`hermes_client` are skipped automatically when Hermes is unreachable.
"""
import os
import signal
import socket
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

STRATEGY_ID = os.environ.get("ALT_AGI_STRATEGY_ID", "ALT-ORB-01")
EVAL_TOKEN = "agent-eval-token"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("", 0))
        return s.getsockname()[1]


def _wait(base_url: str, timeout: int = 20) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base_url}/health", timeout=2).status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.4)
    return False


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ts(dt: datetime) -> str:
    return dt.isoformat()


@pytest.fixture(scope="module")
def live_server():
    """Start alt-agi on a free port with in-memory DuckDB. Yield (base_url, token)."""
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env.update({
        "ALT_AGI_PORT": str(port),
        "ALT_AGI_DB_PATH": ":memory:",
        "ALT_AGI_ENVIRONMENT": "test",
        "ALT_AGI_API_TOKEN": EVAL_TOKEN,
        "ALT_AGI_PIPELINE_ENABLED": "false",
        "ALT_AGI_LOG_LEVEL": "WARNING",
    })
    proc = subprocess.Popen(
        ["python", "-m", "uvicorn", "alt_agi.main:app",
         "--host", "127.0.0.1", "--port", str(port), "--workers", "1"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    if not _wait(base_url):
        proc.kill()
        pytest.fail("alt-agi failed to start for agent evals")

    yield base_url, EVAL_TOKEN

    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture
def api(live_server):
    """Return a callable that calls the alt-agi API."""
    base_url, token = live_server
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _call(method: str, path: str, **kwargs):
        return httpx.request(method, f"{base_url}{path}", headers=headers, timeout=30, **kwargs)

    _call.base_url = base_url
    _call.token = token
    return _call


@pytest.fixture
def hermes_client(live_server):
    """
    Return a function that runs `hermes -z <prompt>` with the eval server env.
    Skips the test automatically if Hermes is not available.
    """
    base_url, token = live_server

    # Check Hermes is reachable
    try:
        result = subprocess.run(
            ["hermes", "-z", "Reply with just the word: pong"],
            capture_output=True, text=True, timeout=15,
        )
        if "pong" not in result.stdout.lower():
            pytest.skip("hermes -z pong did not respond — skipping agent eval")
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pytest.skip("hermes CLI not found or timed out — skipping agent eval")

    def _run(prompt: str, timeout: int = 240) -> tuple[str, int]:
        env = os.environ.copy()
        env.update({
            "ALT_AGI_API_URL": base_url,
            "ALT_AGI_API_TOKEN": token,
            "ALT_AGI_STRATEGY_ID": STRATEGY_ID,
            "ALT_AGI_ENVIRONMENT": "test",
        })
        try:
            r = subprocess.run(
                ["hermes", "-z", prompt],
                capture_output=True, text=True, timeout=timeout, env=env,
            )
            return (r.stdout.strip() or r.stderr.strip()), r.returncode
        except subprocess.TimeoutExpired:
            return "", -1

    return _run


# ── seed helpers shared across tests ──────────────────────────────────────────

def _ctx(source_type: str = "SYNTHETIC_FIXTURE") -> dict:
    return {
        "installation_id": "agent-eval",
        "environment": "test",
        "account_ref": "eval",
        "strategy_id": STRATEGY_ID,
        "strategy_version": "1.0.0",
        "config_digest": "eval-cfg",
        "data_feed": "eval",
        "source_type": source_type,
    }


def seed_market_snapshot(api) -> str:
    snap_id = f"eval-mkt-{uuid.uuid4().hex[:8]}"
    now = _utcnow()
    r = api("POST", "/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "MARKET",
        "context": _ctx("PUBLIC_OBSERVATION"),
        "source_ref": "yahoo-eval",
        "content_digest": f"mkt-{snap_id}",
        "observed_at": _ts(now - timedelta(minutes=5)),
        "available_at": _ts(now),
        "quality": "COMPLETE",
        "payload": {
            "spy_close": 585.0, "spy_prev_close": 581.0,
            "qqq_close": 490.0, "vix_close": 18.5,
            "spy_returns": [0.002, -0.001, 0.003, 0.001, 0.0015,
                            -0.0005, 0.002, 0.001, 0.003, 0.001],
            "advance": 2100, "decline": 950,
        },
    })
    assert r.status_code in (200, 201), f"seed_market_snapshot failed: {r.text}"
    return snap_id


def seed_candidate_snapshot(api) -> str:
    snap_id = f"eval-cand-{uuid.uuid4().hex[:8]}"
    now = _utcnow()
    r = api("POST", "/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "CANDIDATES",
        "context": _ctx(),
        "source_ref": "orb-eval",
        "content_digest": f"cand-{snap_id}",
        "observed_at": _ts(now - timedelta(minutes=10)),
        "available_at": _ts(now - timedelta(minutes=10)),
        "quality": "COMPLETE",
        "payload": {
            "candidates": [
                {"symbol": "NVDA", "gap_pct": 2.5, "relative_volume": 3.2,
                 "atr": 5.2, "or_open": 850.0, "or_low": 843.0},
                {"symbol": "AMD",  "gap_pct": 1.8, "relative_volume": 2.1,
                 "atr": 3.1, "or_open": 155.0, "or_low": 152.5},
            ],
        },
    })
    assert r.status_code in (200, 201), f"seed_candidate_snapshot failed: {r.text}"
    return snap_id


def seed_deterministic_regime(api, market_snap_id: str) -> str:
    intel_id = f"eval-regime-det-{uuid.uuid4().hex[:8]}"
    now = _utcnow()
    r = api("POST", "/v1/intelligence", json={
        "intelligence_id": intel_id,
        "producer_run_id": f"run-{uuid.uuid4().hex[:6]}",
        "skill_name": "market-regime",
        "skill_version": "1.1.0",
        "model_id": "deterministic",
        "context": _ctx("PUBLIC_OBSERVATION"),
        "input_snapshot_ids": [market_snap_id],
        "as_of": _ts(now),
        "valid_until": _ts(now + timedelta(hours=4)),
        "status": "COMPLETE",
        "evidence": [],
        "findings": [{"finding": "Deterministic regime: BULLISH+TRENDING+NORMAL.", "evidence_ids": []}],
        "metrics": {"spy_gap_pct": 0.69},
        "typed_output_type": "MarketRegimeAssessment",
        "typed_output": {
            "direction": "BULLISH",
            "structure": "TRENDING",
            "volatility": "NORMAL",
            "methodology_id": "market-regime-v1",
            "methodology_version": "1.0.0",
            "observation_window_days": 10,
            "quantitative_features": {
                "spy_gap_pct": "0.0069", "realized_vol_ann": "0.138",
                "vix": "18.5", "advance_decline_ratio": "2.21",
            },
            "evidence_ids": [market_snap_id],
            "tail_scenarios": [],
            "orb_implications": "",
        },
        "summary": "Deterministic: BULLISH+TRENDING+NORMAL. Agent may supersede.",
    })
    assert r.status_code in (200, 201), f"seed_deterministic_regime failed: {r.text}"
    return intel_id


def seed_deterministic_catalyst(api, candidate_snap_id: str) -> str:
    intel_id = f"eval-catalyst-det-{uuid.uuid4().hex[:8]}"
    now = _utcnow()
    r = api("POST", "/v1/intelligence", json={
        "intelligence_id": intel_id,
        "producer_run_id": f"run-{uuid.uuid4().hex[:6]}",
        "skill_name": "catalyst-research",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": _ctx(),
        "input_snapshot_ids": [candidate_snap_id],
        "as_of": _ts(now),
        "valid_until": _ts(now + timedelta(hours=4)),
        "status": "COMPLETE",
        "evidence": [],
        "findings": [{"finding": "Keyword classification — agent may supersede.", "evidence_ids": []}],
        "metrics": {"confirmed_count": 1},
        "typed_output_type": "CatalystAssessment",
        "typed_output": {
            "catalysts": [
                {
                    "symbol": "NVDA",
                    "status": "CONFIRMED",
                    "category": "OTHER",
                    "publication_time": _ts(now - timedelta(hours=2)),
                    "availability_time": _ts(now - timedelta(hours=2)),
                    "source_reference": "news-eval-nvda",
                    "factual_summary": "Analyst upgrades NVDA price target — keyword matched.",
                    "evidence_ids": [],
                },
                {
                    "symbol": "AMD",
                    "status": "UNVERIFIED",
                    "category": "INDUSTRY",
                    "publication_time": None,
                    "availability_time": None,
                    "source_reference": "news-eval-amd",
                    "factual_summary": "AMD sector momentum — insufficient keyword signal.",
                    "evidence_ids": [],
                },
            ],
        },
        "summary": "Keyword classification — agent may supersede.",
    })
    assert r.status_code in (200, 201), f"seed_deterministic_catalyst failed: {r.text}"
    return intel_id


def seed_deterministic_ranking(
    api, candidate_snap_id: str, regime_id: str, catalyst_id: str
) -> str:
    intel_id = f"eval-ranking-det-{uuid.uuid4().hex[:8]}"
    now = _utcnow()
    r = api("POST", "/v1/intelligence", json={
        "intelligence_id": intel_id,
        "producer_run_id": f"run-{uuid.uuid4().hex[:6]}",
        "skill_name": "opportunity-ranking",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": _ctx(),
        "input_snapshot_ids": [candidate_snap_id],
        "as_of": _ts(now),
        "valid_until": _ts(now + timedelta(hours=4)),
        "status": "COMPLETE",
        "evidence": [],
        "findings": [{"finding": "Deterministic ranking. Agent may supersede.", "evidence_ids": []}],
        "metrics": {"ranked_count": 2},
        "typed_output_type": "CandidateRanking",
        "typed_output": {
            "candidate_snapshot_id": candidate_snap_id,
            "candidate_content_digest": "eval-digest",
            "ranking_method_id": "contextual-rvol-v1",
            "ranking_method_version": "1.0.0",
            "feature_definition_version": "1.0.0",
            "completeness": "COMPLETE",
            "rankings": [
                {
                    "symbol": "NVDA", "baseline_rank": 1, "contextual_rank": 1,
                    "feature_contributions": {"relative_volume": 0.8},
                    "evidence_ids": [],
                    "predicted_return_pct": 1.82, "risk_estimate_pct": 0.82,
                },
                {
                    "symbol": "AMD", "baseline_rank": 2, "contextual_rank": 2,
                    "feature_contributions": {"relative_volume": 0.5},
                    "evidence_ids": [],
                    "predicted_return_pct": 1.20, "risk_estimate_pct": 1.61,
                },
            ],
        },
        "summary": "Deterministic ranking: NVDA #1, AMD #2. Agent may supersede.",
    })
    assert r.status_code in (200, 201), f"seed_deterministic_ranking failed: {r.text}"
    return intel_id


def seed_trade_outcome(api) -> str:
    snap_id = f"eval-trade-{uuid.uuid4().hex[:8]}"
    now = _utcnow()
    r = api("POST", "/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "TRADE_OUTCOME",
        "context": _ctx("PAPER_ACTUAL"),
        "source_ref": "orb-worker-eval",
        "content_digest": f"trade-{snap_id}",
        "observed_at": _ts(now - timedelta(hours=5)),
        "available_at": _ts(now - timedelta(hours=1)),
        "quality": "COMPLETE",
        "payload": {
            "session_date": now.strftime("%Y-%m-%d"),
            "closed_trades": [
                {"symbol": "NVDA", "gross_pnl": 185.0, "costs_known": True},
                {"symbol": "AMD",  "gross_pnl": -42.0,  "costs_known": True},
            ],
        },
    })
    assert r.status_code in (200, 201), f"seed_trade_outcome failed: {r.text}"
    return snap_id


def get_intelligence(api, typed_output_type: str) -> list[dict]:
    r = api("GET", "/v1/intelligence", params={
        "typed_output_type": typed_output_type,
        "strategy_id": STRATEGY_ID,
        "exclude_expired": "false",
        "exclude_fixtures": "false",
        "limit": "10",
    })
    return r.json().get("items", [])


def agent_tier_records(api, typed_output_type: str) -> list[dict]:
    return [r for r in get_intelligence(api, typed_output_type)
            if r.get("model_id") != "deterministic"]
