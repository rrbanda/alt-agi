---
title: Strategy Integration
description: How to wire any algorithmic trading strategy to consume alt-agi intelligence without blocking the order path.
---

# How to Integrate a Trading Strategy with alt-agi

This guide walks you through wiring any algorithmic trading strategy (ORB, momentum, mean-reversion, pairs) to alt-agi's intelligence layer. By the end you'll have a strategy that reads typed intelligence, fails open when it's unavailable, and publishes its own observations back for analysis.

**Prerequisites:** Service running and reachable. See [quickstart](../quickstart.md) if not. You'll need `httpx` installed (`pip install httpx`).

> [!TIP]
> Always fail open. If intelligence is unavailable or stale, your strategy should proceed with its baseline behavior — not wait or block. Waiting for intelligence in the order path defeats the purpose of the two-tier design.

---

## The integration contract

Your strategy does three things:

| Your strategy | alt-agi |
|---|---|
| Publishes observation **snapshots** (candidates, executions, performance) | Stores evidence, runs analytics |
| Reads **intelligence** before gate decisions | Returns typed, evidence-backed outputs |
| Publishes **consumption events** | Tracks which intelligence was applied |

alt-agi never submits orders. It is not in your critical path unless you choose to put it there. The recommended pattern: cache intelligence locally, refresh asynchronously, fail open when stale.

---

## Step 1 — Set up your client

```python
import httpx
import os

BASE    = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
TOKEN   = os.environ.get("ALT_AGI_API_TOKEN", "")
STRAT   = os.environ.get("ALT_AGI_STRATEGY_ID", "MY-STRATEGY-01")
ENV     = os.environ.get("ALT_AGI_ENVIRONMENT", "paper")  # paper | live
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

def get(path: str, **params) -> dict:
    resp = httpx.get(f"{BASE}{path}", headers=HEADERS, params=params, timeout=15)
    resp.raise_for_status()
    return resp.json()

def post(path: str, body: dict) -> dict:
    resp = httpx.post(f"{BASE}{path}", json=body, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.json()
```

---

## Step 2 — Check the kill switch before every entry

Before entering any position, poll the halt endpoint. Treat any non-200 response as a halt (fail-safe behavior).

```python
def trading_allowed() -> bool:
    try:
        status = get("/v1/risk/status")
        return status.get("trading_allowed", True)
    except Exception:
        return True  # fail open — service unreachable = use baseline behavior
```

**Warning:** A container restart clears the halt state (intentional — safe-to-trade is the default). If you need persistent halts, track them in your strategy's own state store and call `POST /v1/risk/halt` again on restart.

---

## Step 3 — The polling pattern (cached, non-blocking)

Never call alt-agi in the microsecond order path. Cache intelligence and refresh asynchronously:

```python
import threading
import time

class IntelligenceGate:
    def __init__(self):
        self._lock = threading.Lock()
        self._regime: dict | None = None
        self._ranking: dict | None = None
        self._last_refresh = 0.0
        self._ttl = 60.0  # seconds

    def _refresh(self):
        """Background refresh — called from a daemon thread."""
        try:
            regime_resp = get(
                "/v1/intelligence",
                typed_output_type="MarketRegimeAssessment",
                strategy_id=STRAT,
                environment=ENV,
                exclude_expired="true",
                exclude_superseded="true",
                limit=1,
            )
            ranking_resp = get(
                "/v1/intelligence",
                typed_output_type="CandidateRanking",
                strategy_id=STRAT,
                environment=ENV,
                exclude_expired="true",
                exclude_superseded="true",
                limit=1,
            )
            with self._lock:
                items = regime_resp.get("items", [])
                self._regime = items[0].get("typed_output") if items else None
                items = ranking_resp.get("items", [])
                self._ranking = items[0].get("typed_output") if items else None
                self._last_refresh = time.monotonic()
        except Exception as e:
            print(f"[IntelligenceGate] refresh failed: {e}")

    def start(self):
        """Start background refresh thread."""
        def _loop():
            while True:
                self._refresh()
                time.sleep(self._ttl)
        t = threading.Thread(target=_loop, daemon=True)
        t.start()

    def get_regime(self) -> dict | None:
        with self._lock:
            return self._regime

    def should_enter(self, symbol: str) -> tuple[bool, str]:
        """Return (allow_entry, reason). Fails open when intelligence is absent."""
        if not trading_allowed():
            return False, "risk/halt active"

        regime = self.get_regime()
        if regime is None:
            return True, "no intelligence — baseline behavior"  # fail open

        direction = regime.get("direction", "UNKNOWN")
        volatility = regime.get("volatility", "UNKNOWN")

        if direction == "BEARISH":
            return False, f"market regime BEARISH — gate closed"
        if volatility == "HIGH":
            return True, f"market HIGH volatility — reduced sizing recommended"
        return True, f"market {direction} {volatility}"
```

**Tip:** Start the gate at process startup, not at the first trade: `gate = IntelligenceGate(); gate.start()`

---

## Step 4 — Publish a candidates snapshot

Before requesting candidate ranking intelligence, publish your candidate list as a snapshot:

```python
import uuid
from datetime import datetime, timezone, timedelta

def now() -> str:
    return datetime.now(timezone.utc).isoformat()

def publish_candidates(candidates: list[dict]) -> str:
    """Publish ORB candidates and return snapshot_id."""
    freeze_time = now()
    snapshot_id = f"cand-{STRAT}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}"

    snap = {
        "snapshot_id": snapshot_id,
        "snapshot_type": "CANDIDATES",
        "context": {
            "installation_id": "my-strategy-worker",
            "environment": ENV,       # "paper" or "live"
            "strategy_id": STRAT,
            "strategy_version": "1.0.0",
            "session_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "source_type": "PAPER_ACTUAL",  # or LIVE_ACTUAL for live trading
        },
        "source_ref": "orb-worker",
        "content_digest": str(uuid.uuid4()),
        "observed_at": freeze_time,
        "available_at": freeze_time,
        "quality": "COMPLETE",
        "payload": {
            "session_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "freeze_timestamp": freeze_time,
            "candidates": candidates,
            "candidate_count": len(candidates),
            "content_digest": str(uuid.uuid4()),
        },
        "limitations": [],
    }
    result = post("/v1/snapshots", snap)
    return snapshot_id
```

Each candidate entry should include at minimum:
```python
{
    "symbol": "NVDA",
    "baseline_rank": 1,
    "or_open": "510.00",
    "or_high": "515.50",
    "or_low": "509.00",
    "or_close": "514.80",
    "or_volume": 320000,
    "relative_volume": "2.8",
    "atr": "12.50",
    "static_eligible": True,
    "freeze_timestamp": freeze_time,
    "strategy_version": "1.0.0",
    "candidate_digest": "nvda-digest-abc123",
}
```

---

## Step 5 — Environment scoping

Paper and live strategies write to separate intelligence namespaces. Set `source_type` on every snapshot and every intelligence record context:

| Trading mode | `source_type` | `environment` |
|---|---|---|
| Alpaca Paper account | `PAPER_ACTUAL` | `paper` |
| Live broker account | `LIVE_ACTUAL` | `live` |
| Public market data (Yahoo, SEC) | `PUBLIC_OBSERVATION` | any |
| Backtesting | `HISTORICAL_REPLAY` | `research` |

**Warning:** `LIVE_ACTUAL` intelligence is only returned when querying with `environment=live`. A paper strategy cannot accidentally consume live intelligence, and vice versa. `PUBLIC_OBSERVATION` (market regime, catalysts) is shared across all environments.

---

## Step 6 — Incremental sync for efficient polling

Instead of re-fetching all records every cycle, use `updated_since` to get only records added since your last fetch:

```python
class IncrementalIntelligencePoller:
    def __init__(self):
        self._last_seen: str | None = None

    def poll(self) -> list[dict]:
        params = {
            "strategy_id": STRAT,
            "environment": ENV,
            "exclude_expired": "true",
            "exclude_superseded": "true",
            "limit": 50,
        }
        if self._last_seen:
            params["updated_since"] = self._last_seen

        resp = get("/v1/intelligence", **params)
        items = resp.get("items", [])
        if items:
            # Items arrive newest-first; track the most recent recorded_at
            self._last_seen = items[0].get("recorded_at")
        return items
```

---

## Step 7 — Attribution: linking decisions to intelligence

After every gate decision, publish a consumption event. This closes the feedback loop and lets you analyze whether intelligence-adjusted decisions outperform the baseline.

```python
def publish_consumption_event(
    decision_id: str,
    candidate_snapshot_id: str,
    intelligence_ids_considered: list[str],
    intelligence_ids_applied: list[str],
    actual_decision: dict,
    result: str = "APPLIED",  # APPLIED | SHADOW_ONLY | OVERRIDDEN | SKIPPED
):
    event = {
        "decision_id": decision_id,
        "candidate_snapshot_id": candidate_snapshot_id,
        "intelligence_ids_considered": intelligence_ids_considered,
        "intelligence_ids_applied": intelligence_ids_applied,
        "policy_id": "my-gate-v1",
        "policy_version": "1.0.0",
        "decision_timestamp": now(),
        "baseline_decision": {"action": "uniform_sizing"},
        "evaluated_intelligence_decision": actual_decision,
        "actual_decision": actual_decision,
        "consumption_result": result,
        "reason_code": "RANK_AWARE_GATE",
        "source": "PAPER_ACTUAL",
    }
    # Store locally or publish to your analytics system
    # alt-agi doesn't have a dedicated consumption-event write endpoint —
    # store in TradeOutcomeFeedback or your own database
    return event
```

---

## Step 8 — Strategy-agnostic design

`strategy_id` is just a string. Any strategy works without code changes:

```python
# ORB strategy
STRAT = "ALT-ORB-01"
ENV   = "paper"

# Momentum strategy on the same service
STRAT = "MOM-SPY-01"
ENV   = "paper"

# Mean-reversion on live
STRAT = "MR-PAIRS-01"
ENV   = "live"
```

Each strategy gets its own intelligence namespace, isolated by `strategy_id` + `environment`. Skills produce intelligence tagged with the strategy_id passed at publish time; reads filter by the same tag.

**Tip:** Run multiple strategies against a single alt-agi instance. Each strategy's intelligence is scoped and never leaks between strategies.

---

## Position sizing

For Kelly-capped position sizing based on entry/stop spread:

```python
size = get(
    "/v1/risk/position-size",
    symbol="NVDA",
    account_equity="50000",
    entry_price="510.00",
    stop_loss="497.50",
    risk_pct="0.01",      # 1% account risk per trade
    max_fraction="0.10",  # never more than 10% in a single position
)
# → {"symbol":"NVDA","max_shares":40,"max_notional":"20400.00",
#    "stop_distance":"12.50","risk_dollars":"500.00",
#    "kelly_fraction":"0.0408","capped":false}
```

See also: `../concepts/typed-outputs.md` for `PositionSizeRecommendation` (intelligence record format).

---

## Next steps

- [Dashboard Integration](dashboard-integration.md) — add a real-time dashboard over the intelligence layer
- [Configuration](../reference/configuration.md) — set environment variables for production deployment
- [API Reference](../reference/index.md) — complete endpoint reference for intelligence, risk, and analytics
