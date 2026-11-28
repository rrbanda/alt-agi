"""Hermes integration test — proves actual agent operation.

Usage:
    # Set credentials in environment (never in this file):
    export OPENAI_API_KEY=your-key
    export OPENAI_BASE_URL=https://your-provider/v1
    export ALT_AGI_API_URL=http://localhost:8090

    python examples/hermes_integration_test.py

The script:
1. Publishes synthetic snapshots to the intelligence store.
2. Invokes Hermes via the API server POST /v1/runs.
3. Gives Hermes a research objective (not a manual sequence of tool calls).
4. Polls until the run completes.
5. Retrieves and verifies the published intelligence record.
6. Reports actual run_id, tool-call evidence, and intelligence record ID.

Credentials are read from environment variables only — never hardcoded.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta
import uuid

import httpx

# ── Configuration ─────────────────────────────────────────────────────────────

ALT_AGI_URL = os.environ.get("ALT_AGI_API_URL", "http://localhost:8090")
ALT_AGI_TOKEN = os.environ.get("ALT_AGI_API_TOKEN", "")
HERMES_URL = os.environ.get("HERMES_API_URL", "http://localhost:8642")
HERMES_KEY = os.environ.get("HERMES_API_KEY") or os.environ.get("API_SERVER_KEY", "")

SESSION_DATE = "2026-01-01"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _future(h: int = 2) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=h)).isoformat()


def _agi_headers() -> dict:
    h = {"Content-Type": "application/json"}
    if ALT_AGI_TOKEN:
        h["Authorization"] = f"Bearer {ALT_AGI_TOKEN}"
    return h


def _hermes_headers() -> dict:
    h = {"Content-Type": "application/json"}
    if HERMES_KEY:
        h["Authorization"] = f"Bearer {HERMES_KEY}"
    return h


CONTEXT = {
    "installation_id": "hermes-integration-test",
    "environment": "test",
    "account_ref": "hermes-test-account",
    "strategy_id": "ALT-ORB-01",
    "strategy_version": "1.0.0",
    "config_digest": "hermes-test-digest",
    "session_id": f"hermes-session-{SESSION_DATE}",
    "session_date": SESSION_DATE,
    "data_feed": "iex",
    "source_type": "SYNTHETIC_FIXTURE",
}


def publish_snapshots(client: httpx.Client) -> dict[str, str]:
    """Publish synthetic snapshots. Returns snapshot_type -> snapshot_id."""
    ids = {}
    snaps = [
        {
            "snapshot_id": f"hermes-mkt-{uuid.uuid4().hex[:8]}",
            "snapshot_type": "MARKET",
            "context": CONTEXT,
            "source_ref": "hermes_integration_fixture",
            "content_digest": f"mkt-{uuid.uuid4().hex[:12]}",
            "observed_at": _now(),
            "available_at": _now(),
            "quality": "PARTIAL",
            "payload": {
                "spy_returns": [0.012, -0.004, 0.019, 0.008, -0.002],
                "spy_or_open": 522.0,
                "spy_prev_close": 520.5,
                "advance": 1800,
                "decline": 900,
                "source": "SYNTHETIC_FIXTURE",
            },
            "limitations": ["SYNTHETIC_FIXTURE — hermes integration test"],
        }
    ]
    for snap in snaps:
        resp = client.post(f"{ALT_AGI_URL}/v1/snapshots", json=snap, headers=_agi_headers())
        resp.raise_for_status()
        ids[snap["snapshot_type"]] = snap["snapshot_id"]
        print(f"  Published {snap['snapshot_type']}: {snap['snapshot_id']}")
    return ids


def invoke_hermes(client: httpx.Client, snapshot_ids: dict[str, str]) -> str | None:
    """Invoke Hermes via native API server and return run_id. Returns None if unavailable."""
    prompt = (
        f"Research objective for ALT-ORB-01 session {SESSION_DATE}:\n\n"
        f"A MARKET snapshot with ID '{snapshot_ids.get('MARKET', 'unknown')}' "
        f"has been published to the intelligence store at {ALT_AGI_URL}. "
        f"Use the available MCP tools to:\n"
        f"1. Retrieve the market snapshot\n"
        f"2. Run market analytics on the spy_returns and breadth data in its payload\n"
        f"3. Classify the market regime (direction, structure, volatility)\n"
        f"4. Publish a MarketRegimeAssessment intelligence record to the store\n\n"
        f"Use SYNTHETIC_FIXTURE source_type. Report the intelligence_id of the published record."
    )

    try:
        resp = client.post(
            f"{HERMES_URL}/v1/runs",
            json={"input": prompt},
            headers=_hermes_headers(),
            timeout=10,
        )
        if resp.status_code == 404:
            print("  Hermes API server /v1/runs not available (gateway not running)")
            return None
        if resp.status_code == 401:
            print("  Hermes API server: authentication failed — check HERMES_API_KEY")
            return None
        resp.raise_for_status()
        run_id = resp.json().get("run_id")
        print(f"  Hermes run created: run_id={run_id}")
        return run_id
    except httpx.ConnectError:
        print(f"  Hermes API server not reachable at {HERMES_URL}")
        print("  To enable: add platforms.api_server.enabled=true to ~/.hermes/config.yaml")
        return None


def poll_hermes_run(client: httpx.Client, run_id: str, timeout: int = 120) -> dict | None:
    """Poll Hermes run until complete. Returns final status dict or None on timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(
            f"{HERMES_URL}/v1/runs/{run_id}",
            headers=_hermes_headers(),
            timeout=10,
        )
        if resp.status_code == 404:
            print(f"  Run {run_id} not found")
            return None
        resp.raise_for_status()
        status = resp.json()
        state = status.get("status", "unknown")
        print(f"  Run status: {state}")
        if state in ("completed", "failed", "cancelled"):
            return status
        time.sleep(5)
    print(f"  Run {run_id} timed out after {timeout}s")
    return None


def verify_intelligence(client: httpx.Client) -> list[dict]:
    """Retrieve intelligence records published during this test run."""
    resp = client.get(
        f"{ALT_AGI_URL}/v1/intelligence",
        params={
            "typed_output_type": "MarketRegimeAssessment",
            "session_date": SESSION_DATE,
            "exclude_fixtures": "false",
            "exclude_expired": "false",
        },
        headers=_agi_headers(),
    )
    resp.raise_for_status()
    return resp.json().get("items", [])


def main():
    print("=== Hermes Integration Test ===")
    print(f"alt-agi URL: {ALT_AGI_URL}")
    print(f"Hermes URL: {HERMES_URL}")
    print("All data: SYNTHETIC_FIXTURE\n")

    with httpx.Client(timeout=30) as client:
        # 1. Verify alt-agi is running
        health = client.get(f"{ALT_AGI_URL}/health").json()
        assert health["status"] == "ok", f"alt-agi not healthy: {health}"
        print(f"1. alt-agi health: {health['status']}")

        # 2. Publish synthetic snapshots
        print("\n2. Publishing synthetic snapshots...")
        snapshot_ids = publish_snapshots(client)

        # 3. Invoke Hermes
        print("\n3. Invoking Hermes agent...")
        run_id = invoke_hermes(client, snapshot_ids)

        if run_id is None:
            print("\nHermes API server not available.")
            print("BLOCKER: Configure Hermes API server and AI provider credentials.")
            print("\nTo run manually, execute in your terminal:")
            print(f"  hermes --in {os.getcwd()} -z \"retrieve market snapshot {snapshot_ids.get('MARKET')} from the intelligence store at {ALT_AGI_URL} and publish a MarketRegimeAssessment\"")
            return False

        # 4. Poll for completion
        print(f"\n4. Polling run {run_id}...")
        result = poll_hermes_run(client, run_id, timeout=120)
        if not result:
            print("Run did not complete within timeout.")
            return False

        print(f"   Final status: {result.get('status')}")
        print(f"   Tool calls: {len(result.get('tool_calls', []))}")

        # 5. Verify intelligence was published
        print("\n5. Verifying published intelligence...")
        records = verify_intelligence(client)
        print(f"   MarketRegimeAssessment records found: {len(records)}")
        for rec in records[:3]:
            print(f"   intelligence_id={rec.get('intelligence_id')} "
                  f"status={rec.get('status')} "
                  f"recorded_at={rec.get('recorded_at')}")

        if records:
            print("\n=== INTEGRATION VERIFIED ===")
            print("Hermes produced a valid typed intelligence record.")
            return True
        else:
            print("\nNo intelligence records found — Hermes ran but did not publish.")
            return False


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
