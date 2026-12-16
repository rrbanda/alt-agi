"""
Agent eval fixtures — a live alt-agi process plus seeding helpers.

Part 1 (deterministic, no agent) always runs:
    uv run pytest tests/agent/ -m "agent_eval and not requires_hermes" -v

Part 2 (requires_hermes) drives a REAL Hermes API server end to end:

    alt-agi ──POST /v1/runs──▶ hermes gateway ──MCP (streamable HTTP)──▶ alt-agi /mcp

Setup (once):
  1. Start Hermes with the checked-in profile and the API server enabled, e.g.
       podman compose --profile hermes up -d hermes   (see compose.yaml), or locally:
       HERMES_HOME=<dir with agent-profiles/hermes/altagi/config.yaml as config.yaml>
       API_SERVER_ENABLED=true API_SERVER_KEY=<key> ALT_AGI_HERMES_TOKEN=<hermes token> \
       ALT_AGI_MCP_URL=http://127.0.0.1:<ALT_AGI_EVAL_PORT>/mcp hermes gateway run
     The profile's mcp_servers.altagi entry must point at this eval server's /mcp.
  2. Export for pytest:
       HERMES_GATEWAY_URL=http://127.0.0.1:8642
       HERMES_API_SERVER_KEY=<key>
       ALT_AGI_HERMES_TOKEN=<same hermes token, >= 16 chars>
       ALT_AGI_EVAL_PORT=<fixed port Hermes's MCP config points at>   (default: random)
  3. uv run pytest tests/agent/ -m requires_hermes -v

The eval server runs with auth ON: the seeding client uses an admin token; Hermes
connects to /mcp with its own write-scoped `hermes` principal.
"""
import json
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
EVAL_TOKEN = "agent-eval-admin-token-0123456789"
HERMES_TOKEN = os.environ.get("ALT_AGI_HERMES_TOKEN", "agent-eval-hermes-token-0123456789")
HERMES_GATEWAY_URL = os.environ.get("HERMES_GATEWAY_URL", "")
HERMES_API_SERVER_KEY = os.environ.get("HERMES_API_SERVER_KEY", "")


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
    port = int(os.environ.get("ALT_AGI_EVAL_PORT") or _free_port())
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env.update({
        "ALT_AGI_PORT": str(port),
        "ALT_AGI_DB_PATH": ":memory:",
        "ALT_AGI_ENVIRONMENT": "development",       # auth ON
        "ALT_AGI_API_TOKENS": json.dumps([
            {"name": "operator", "token": EVAL_TOKEN, "scopes": ["admin"]},
            {"name": "hermes", "token": HERMES_TOKEN, "scopes": ["write"]},
        ]),
        "ALT_AGI_DETERMINISTIC_PRODUCERS": "operator",   # seeding plays the pipeline
        "ALT_AGI_AGENT_URL": HERMES_GATEWAY_URL,
        "ALT_AGI_AGENT_API_KEY": HERMES_API_SERVER_KEY,
        "ALT_AGI_AGENT_SCHEDULE": "",                   # tests trigger runs explicitly
        "ALT_AGI_MCP_ENABLED": "true",                  # /mcp even when no gateway URL is set
        "ALT_AGI_PIPELINE_ENABLED": "false",
        "ALT_AGI_BACKUP_SCHEDULE_ENABLED": "false",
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
def agent_run(api):
    """Trigger an agent skill through alt-agi (POST /v1/agent/runs) against the real
    Hermes gateway and wait for the run ledger entry to finish. Skips unless
    HERMES_GATEWAY_URL / HERMES_API_SERVER_KEY are set and the gateway answers."""
    if not (HERMES_GATEWAY_URL and HERMES_API_SERVER_KEY):
        pytest.skip("HERMES_GATEWAY_URL / HERMES_API_SERVER_KEY not set — skipping real-gateway eval")
    try:
        r = httpx.get(f"{HERMES_GATEWAY_URL.rstrip('/')}/v1/models",
                      headers={"Authorization": f"Bearer {HERMES_API_SERVER_KEY}"}, timeout=5)
        if r.status_code != 200:
            pytest.skip(f"Hermes gateway answered HTTP {r.status_code}")
    except httpx.HTTPError as exc:
        pytest.skip(f"Hermes gateway unreachable: {exc}")

    def _run(skill: str, args: dict, timeout: int = 900) -> dict:
        r = api("POST", "/v1/agent/runs", json={"skill": skill, "args": args,
                                               "session_date": args.get("session_date")})
        assert r.status_code == 202, r.text
        run_id = r.json()["run_id"]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            row = api("GET", f"/v1/agent/runs/{run_id}").json()
            if row["status"] not in ("queued", "running"):
                return row
            time.sleep(3)
        pytest.fail(f"agent run {run_id} did not finish in {timeout}s")

    return _run


# ── seed helpers shared across tests ──────────────────────────────────────────

def _ctx(source_type: str = "PAPER_ACTUAL") -> dict:
    # Operational source types (not fixtures) so the agent's default, fixture-excluding
    # reads see the seeded session exactly like a real one.
    from zoneinfo import ZoneInfo
    return {
        "installation_id": "agent-eval",
        "environment": {"PAPER_ACTUAL": "paper", "PUBLIC_OBSERVATION": "public"}.get(source_type, "test"),
        "session_date": datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d"),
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
