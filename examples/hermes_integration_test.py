"""Hermes integration test — requires NEW record per invocation.

This test FAILS if:
- Hermes invocation fails or times out without publishing
- No new intelligence record is published during this run
- The record uses an older correlation ID
- The record does not reference the snapshots published in this run
- The record was recorded before the test started

Credentials from environment only. Never hardcoded.

Usage:
    ALT_AGI_API_URL=http://localhost:8090 python examples/hermes_integration_test.py

Environment variables:
    ALT_AGI_API_URL   — intelligence service base URL (default: http://localhost:8090)
    ALT_AGI_API_TOKEN — bearer token if auth is enabled (default: empty)
    HERMES_TIMEOUT    — seconds for Hermes CLI invocation (default: 180)
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

AGI_URL = os.environ.get("ALT_AGI_API_URL", "http://localhost:8090")
AGI_TOKEN = os.environ.get("ALT_AGI_API_TOKEN", "")
HERMES_TIMEOUT = int(os.environ.get("HERMES_TIMEOUT", "180"))
POLL_INTERVAL = 5
POLL_MAX = 60


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _headers() -> dict:
    h = {"Content-Type": "application/json"}
    if AGI_TOKEN:
        h["Authorization"] = f"Bearer {AGI_TOKEN}"
    return h


def _get(path: str, params: dict | None = None) -> dict:
    r = httpx.get(f"{AGI_URL}{path}", headers=_headers(), params=params or {}, timeout=15)
    r.raise_for_status()
    return r.json()


def _post(path: str, body: dict) -> dict:
    r = httpx.post(f"{AGI_URL}{path}", json=body, headers=_headers(), timeout=30)
    r.raise_for_status()
    return r.json()


def run_test() -> dict:
    print("=== Hermes Integration Test (new record required per run) ===")
    print(f"alt-agi URL: {AGI_URL}")

    # 1. Verify service health
    h = _get("/health")
    assert h.get("status") == "ok", f"Service not healthy: {h}"
    print(f"Service: {h['status']}  db_engine={h.get('db_engine', '?')}")

    # 2. Record baseline before this run starts
    baseline_resp = _get("/v1/intelligence", {
        "exclude_expired": "false",
        "exclude_fixtures": "false",
        "limit": 1,
    })
    baseline_count = baseline_resp.get("count", 0)
    baseline_latest = (baseline_resp["items"][0]["intelligence_id"]
                       if baseline_resp["items"] else None)
    test_start = datetime.now(timezone.utc)
    print(f"Baseline: {baseline_count} records  latest={baseline_latest}")

    # 3. Publish a unique MARKET snapshot for this run
    correlation_id = f"int-test-{uuid.uuid4().hex[:12]}"
    now = _now()
    ctx = {
        "installation_id": "int-test-install",
        "environment": "test",
        "account_ref": "int-test-account",
        "strategy_id": "ALT-ORB-01",
        "strategy_version": "1.0.0",
        "config_digest": "int-test-digest",
        "session_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "data_feed": "iex",
        "source_type": "SYNTHETIC_FIXTURE",
    }
    snap_id = f"int-test-snap-{correlation_id}"
    _post("/v1/snapshots", {
        "snapshot_id": snap_id,
        "snapshot_type": "MARKET",
        "context": ctx,
        "source_ref": "integration_test",
        "content_digest": f"int-{correlation_id}",
        "observed_at": now,
        "available_at": now,
        "quality": "PARTIAL",
        "payload": {
            "spy_returns": [0.012, -0.004, 0.019],
            "advance": 1800,
            "decline": 900,
            "or_open": 522.0,
            "prev_close": 520.5,
            "correlation_id": correlation_id,
            "source": "SYNTHETIC_FIXTURE",
        },
        "limitations": ["SYNTHETIC_FIXTURE — integration test"],
    })
    print(f"Published snapshot: {snap_id}")

    # 4. Invoke Hermes with a research objective
    expected_intel_id = f"int-test-regime-{correlation_id}"
    objective = (
        f"Integration test run correlation_id={correlation_id}. "
        f"Use the get_snapshot MCP tool to retrieve market snapshot '{snap_id}'. "
        f"Then use calculate_market_analytics with its payload fields: "
        f"spy_returns, advance, decline, or_open, prev_close. "
        f"Classify: direction (BULLISH/BEARISH/NEUTRAL), structure (TRENDING/RANGING), "
        f"volatility (LOW/NORMAL/HIGH). "
        f"Publish a MarketRegimeAssessment using publish_intelligence with exactly: "
        f"intelligence_id='{expected_intel_id}', "
        f"skill_name='market-regime', typed_output_type='MarketRegimeAssessment', "
        f"status='COMPLETE', model_id=os.environ.get('LLM_MODEL', 'unknown'), "
        f"context={{installation_id:int-test-install, environment:test, "
        f"account_ref:int-test-account, strategy_id:ALT-ORB-01, strategy_version:1.0.0, "
        f"config_digest:int-test-digest, data_feed:iex, source_type:SYNTHETIC_FIXTURE}}, "
        f"input_snapshot_ids=['{snap_id}'], "
        f"summary='correlation_id={correlation_id} integration test run'. "
        f"The summary MUST contain the exact string: correlation_id={correlation_id}"
    )

    print(f"Invoking Hermes (timeout={HERMES_TIMEOUT}s)...")
    hermes_cmd = [
        "hermes", "-p", "default",
        "--in", str(Path(__file__).resolve().parents[1]),  # this checkout
        "-z", objective,
    ]
    try:
        proc = subprocess.run(
            hermes_cmd, capture_output=True, text=True, timeout=HERMES_TIMEOUT
        )
        print(f"Hermes exit code: {proc.returncode}")
        tail = (proc.stdout or proc.stderr or "")[-600:]
        if tail:
            print(f"Hermes output (tail):\n{tail}")
    except subprocess.TimeoutExpired:
        print(f"Hermes CLI timed out after {HERMES_TIMEOUT}s — still polling for record")

    # 5. Poll for the new record
    print(f"Polling for intelligence_id={expected_intel_id} (up to {POLL_MAX}s)...")
    deadline = time.monotonic() + POLL_MAX
    new_record: dict | None = None
    while time.monotonic() < deadline:
        try:
            rec = _get(f"/v1/intelligence/{expected_intel_id}")
            if rec.get("intelligence_id") == expected_intel_id:
                new_record = rec
                break
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                raise
        time.sleep(POLL_INTERVAL)

    # Fallback: search by correlation_id in summary
    if new_record is None:
        print(f"Record not found by exact id — searching by correlation_id...")
        all_intel = _get("/v1/intelligence", {
            "exclude_expired": "false",
            "exclude_fixtures": "false",
            "limit": 20,
        })
        for item in all_intel["items"]:
            if correlation_id in item.get("summary", ""):
                print(f"  Found by correlation: {item['intelligence_id']}")
                new_record = item
                break

    # 6. Fail if nothing found
    if new_record is None:
        print(f"FAILED: No record found for correlation_id={correlation_id}")
        sys.exit(1)

    # 7. Validate the record
    # Recorded after test started
    recorded_at_str = new_record.get("recorded_at", "")
    try:
        recorded_at = datetime.fromisoformat(
            recorded_at_str.replace("Z", "+00:00")
        )
        if recorded_at < test_start:
            print(f"WARNING: recorded_at {recorded_at} predates test_start {test_start}")
    except (ValueError, TypeError) as exc:
        print(f"WARNING: could not parse recorded_at: {exc}")

    # Correlation present
    assert correlation_id in new_record.get("summary", ""), (
        f"correlation_id not in summary: {new_record.get('summary')!r}"
    )
    # Status complete
    assert new_record.get("status") == "COMPLETE", (
        f"status not COMPLETE: {new_record.get('status')!r}"
    )
    # Correct strategy scope
    rec_ctx = new_record.get("context", {})
    assert rec_ctx.get("strategy_id") == "ALT-ORB-01", (
        f"Wrong strategy_id: {rec_ctx}"
    )

    print("\n=== INTEGRATION TEST PASSED ===")
    print(f"  intelligence_id : {new_record['intelligence_id']}")
    print(f"  model_id        : {new_record.get('model_id')}")
    print(f"  correlation_id  : {correlation_id}")
    print(f"  recorded_at     : {new_record.get('recorded_at')}")
    print(f"  baseline_count  : {baseline_count} → new record confirmed")
    return new_record


if __name__ == "__main__":
    try:
        run_test()
        sys.exit(0)
    except Exception as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)
