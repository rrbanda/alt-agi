---
title: Strategy Integration
description: How to wire any algorithmic trading strategy to consume alt-agi intelligence without blocking the order path.
---

# Strategy Integration Guide

This guide walks through wiring an algorithmic trading strategy to alt-agi's intelligence layer. The examples are written for the ORB (Opening Range Breakout) workflow but the patterns apply to any strategy.

**Prerequisites:** Service running and reachable. See [quickstart](../quickstart.md) if not. You'll need `httpx` installed (`pip install httpx`).

> [!IMPORTANT]
> Always fail open. If intelligence is unavailable or stale, your strategy should proceed with its baseline behavior — not wait or block. Waiting for intelligence in the order path defeats the purpose of the two-tier design.

---

## The integration contract

Your strategy does three things with alt-agi:

| Your strategy | alt-agi |
|---|---|
| Publishes observation **snapshots** (candidates, executions, performance) | Stores evidence, runs analytics, fires pipeline |
| Reads **intelligence** before gate decisions | Returns typed, schema-validated outputs |
| Publishes **trade outcomes** after session close | Closes the feedback loop for the session-debrief skill |

alt-agi never submits orders. It is not in your critical path unless you choose to put it there. The recommended pattern: cache intelligence locally, refresh asynchronously, fail open when stale.

---

## Step 1 — Set up your client

```python
import httpx
import os

BASE    = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
TOKEN   = os.environ.get("ALT_AGI_API_TOKEN", "")
STRAT   = os.environ.get("ALT_AGI_STRATEGY_ID", "ALT-ORB-01")
ENV     = os.environ.get("ALT_AGI_ENVIRONMENT", "paper")  # "paper" | "live"
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

def agi_get(path: str, **params) -> dict:
    resp = httpx.get(f"{BASE}{path}", headers=HEADERS, params=params, timeout=15)
    resp.raise_for_status()
    return resp.json()

def agi_post(path: str, body: dict) -> dict:
    resp = httpx.post(f"{BASE}{path}", json=body, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.json()
```

---

## Step 2 — Fetch pre-session market intelligence

Before the opening bell, read the latest market regime and candidate ranking. Always pass `exclude_superseded=true` — this ensures you read the latest revision of each deterministic record. Agent-tier output is advisory (`AdvisoryAnalysis`) and never replaces these records.

```python
def fetch_market_regime() -> dict | None:
    """Read the latest market regime assessment. Returns None if none exists."""
    try:
        resp = agi_get(
            "/v1/intelligence",
            typed_output_type="MarketRegimeAssessment",
            strategy_id=STRAT,
            environment=ENV,
            exclude_expired="true",
            exclude_superseded="true",
            limit=1,
        )
        items = resp.get("items", [])
        if not items:
            return None
        return items[0]["typed_output"]
    except Exception as e:
        print(f"[alt-agi] regime fetch failed: {e}")
        return None  # fail open


def fetch_candidate_ranking() -> dict | None:
    """Read the latest candidate ranking. Returns None if none exists."""
    try:
        resp = agi_get(
            "/v1/intelligence",
            typed_output_type="CandidateRanking",
            strategy_id=STRAT,
            environment=ENV,
            exclude_expired="true",
            exclude_superseded="true",
            limit=1,
        )
        items = resp.get("items", [])
        if not items:
            return None
        return items[0]["typed_output"]
    except Exception as e:
        print(f"[alt-agi] ranking fetch failed: {e}")
        return None  # fail open
```

**What to do with the response:**

```python
regime = fetch_market_regime()
if regime is None:
    # No intelligence available — proceed with baseline behavior
    pass

# Key fields to consume:
direction   = regime["direction"]          # "BULLISH" | "BEARISH" | "NEUTRAL"
structure   = regime["structure"]          # "TRENDING" | "RANGING" | "CHOPPY" | "VOLATILE"
volatility  = regime["volatility"]         # "LOW" | "NORMAL" | "HIGH" | "EXTREME"
tail_risk   = regime.get("tail_scenarios", [])  # list of tail scenario dicts
orb_note    = regime.get("orb_implications", "")

# Example: gate logic
if direction == "BEARISH":
    skip_session("market regime BEARISH")
elif volatility in ("HIGH", "EXTREME"):
    reduce_sizing_by(0.5)
```

---

## Step 3 — Consume candidate rankings

The `CandidateRanking` typed output carries per-symbol predictions. Use `contextual_rank` to allocate capital, and `predicted_return_pct` / `risk_estimate_pct` for sizing decisions.

```python
ranking = fetch_candidate_ranking()
if ranking is None:
    # No ranking available — use your own sort order
    pass

for entry in ranking.get("rankings", []):
    symbol    = entry["symbol"]
    rank      = entry["contextual_rank"]          # 1 = best
    predicted = entry.get("predicted_return_pct") # e.g. 1.82 (percent)
    risk_pct  = entry.get("risk_estimate_pct")    # e.g. 0.82 (percent, 1-sigma)
    reasoning = entry.get("reasoning", "")        # optional explanatory text
    model     = entry.get("model_id", "")         # "deterministic" or LLM model name
    
    # Higher predicted_return / lower risk_estimate → larger allocation
    if predicted and risk_pct and risk_pct > 0:
        reward_risk = predicted / risk_pct
```

---

## Step 4 — Check the trading halt signal

Before entering any position, poll the halt endpoint. Treat any non-200 response as a halt (fail-safe).

```python
def trading_allowed() -> bool:
    try:
        status = agi_get("/v1/risk/status")
        return status.get("trading_allowed", True)
    except Exception:
        return True  # service unreachable = fail open, use baseline behavior
```

A container restart clears the halt state (intentional — safe-to-trade is the default). If you need persistent halts, track them in your strategy's own state store and call `POST /v1/risk/halt` again on restart.

---

## Step 5 — Position sizing

Use the ATR-based Kelly position sizing endpoint to compute max shares and notional for a given entry/stop spread:

```python
def compute_position_size(symbol: str, entry_price: float, stop_loss: float) -> dict | None:
    try:
        return agi_get(
            "/v1/risk/position-size",
            symbol=symbol,
            account_equity="50000",
            entry_price=str(entry_price),
            stop_loss=str(stop_loss),
            risk_pct="0.01",      # 1% account risk per trade
            max_fraction="0.10",  # never more than 10% in a single position
        )
    except Exception:
        return None  # fall back to your own sizing

# Response: {"symbol":"NVDA","max_shares":40,"max_notional":"20400.00",
#            "stop_distance":"12.50","risk_dollars":"500.00",
#            "kelly_fraction":"0.0408","capped":false}
```

---

## Step 6 — Publish a candidates snapshot

Before requesting candidate ranking intelligence, publish your candidate list. This creates the evidence anchor that the pipeline uses to scope its work.

```python
import uuid
from datetime import datetime, timezone

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def publish_candidates(candidates: list[dict]) -> str:
    """Publish ORB candidates and return snapshot_id."""
    freeze_time = now_iso()
    session_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    snapshot_id = f"cand-{STRAT}-{session_date}"

    agi_post("/v1/snapshots", {
        "snapshot_id": snapshot_id,
        "snapshot_type": "CANDIDATES",
        "context": {
            "installation_id": "orb-worker",
            "environment": ENV,
            "account_ref": "paper",
            "strategy_id": STRAT,
            "strategy_version": "1.0.0",
            "config_digest": "v1.0",
            "data_feed": "orb",
            "source_type": "PAPER_ACTUAL",  # LIVE_ACTUAL for live trading
        },
        "source_ref": "orb-worker",
        "content_digest": str(uuid.uuid4()),
        "observed_at": freeze_time,
        "available_at": freeze_time,
        "quality": "COMPLETE",
        "payload": {
            "session_date": session_date,
            "freeze_timestamp": freeze_time,
            "candidates": candidates,
            "candidate_count": len(candidates),
        },
    })
    return snapshot_id
```

Each candidate entry should include at minimum:
```python
{
    "symbol": "NVDA",
    "gap_pct": 2.5,          # pre-market gap vs. prior close
    "relative_volume": 3.2,  # vs. 20-day average volume
    "atr": 5.2,              # Average True Range (points)
    "or_open": 850.0,        # opening range open price
    "or_low": 843.0,         # opening range low (used for stop distance)
}
```

---

## Step 7 — Publish trade outcomes after session close

This is the step that closes the feedback loop. Without it, the session-debrief skill cannot compare predictions to actuals, and ranking weights cannot be adjusted.

```python
def publish_trade_outcomes(session_date: str, closed_trades: list[dict]) -> str:
    """Publish session trade outcomes. Call after session close (4:30 PM)."""
    snap_id = f"outcomes-{STRAT}-{session_date}"
    now = now_iso()

    agi_post("/v1/snapshots", {
        "snapshot_id": snap_id,
        "snapshot_type": "TRADE_OUTCOME",
        "context": {
            "installation_id": "orb-worker",
            "environment": ENV,
            "account_ref": "paper",
            "strategy_id": STRAT,
            "strategy_version": "1.0.0",
            "config_digest": "v1.0",
            "data_feed": "orb",
            "source_type": "PAPER_ACTUAL",
        },
        "source_ref": "orb-worker-eod",
        "content_digest": str(uuid.uuid4()),
        "observed_at": now,
        "available_at": now,
        "quality": "COMPLETE",
        "payload": {
            "session_date": session_date,
            "closed_trades": closed_trades,
        },
    })
    return snap_id

# Each closed trade:
# {"symbol": "NVDA", "gross_pnl": 185.0, "costs_known": True}
# {"symbol": "AMD",  "gross_pnl": -42.0,  "costs_known": True}
```

> [!WARNING]
> If you skip this step, the feedback loop is dead. The session-debrief skill produces `INSUFFICIENT_DATA` output and ranking weights are never adjusted. Publish TRADE_OUTCOME snapshots on every session you want intelligence to improve from.

---

## Step 8 — The polling pattern (cached, non-blocking)

Never call alt-agi in the microsecond order path. Cache intelligence and refresh asynchronously:

```python
import threading
import time

class IntelligenceGate:
    def __init__(self):
        self._lock = threading.Lock()
        self._regime: dict | None = None
        self._ranking: dict | None = None
        self._ttl = 60.0  # seconds

    def _refresh(self):
        regime = fetch_market_regime()
        ranking = fetch_candidate_ranking()
        with self._lock:
            if regime is not None:
                self._regime = regime
            if ranking is not None:
                self._ranking = ranking

    def start(self):
        def _loop():
            while True:
                self._refresh()
                time.sleep(self._ttl)
        threading.Thread(target=_loop, daemon=True).start()

    def get_regime(self) -> dict | None:
        with self._lock:
            return self._regime

    def get_ranking(self) -> dict | None:
        with self._lock:
            return self._ranking

    def should_enter(self, symbol: str) -> tuple[bool, str]:
        """Return (allow_entry, reason). Fails open when intelligence is absent."""
        if not trading_allowed():
            return False, "risk halt active"

        regime = self.get_regime()
        if regime is None:
            return True, "no intelligence — baseline behavior"

        direction  = regime.get("direction", "UNKNOWN")
        volatility = regime.get("volatility", "UNKNOWN")

        if direction == "BEARISH":
            return False, "market BEARISH — gate closed"
        if volatility in ("HIGH", "EXTREME"):
            return True, f"market {direction} {volatility} — reduce sizing"
        return True, f"market {direction} {volatility}"

# Start at process initialization, not at first trade
gate = IntelligenceGate()
gate.start()
```

---

## Step 9 — Environment scoping

Paper and live strategies write to separate intelligence namespaces. Set `source_type` on every snapshot and every intelligence record context:

| Trading mode | `source_type` | `environment` |
|---|---|---|
| Alpaca Paper account | `PAPER_ACTUAL` | `paper` |
| Live broker account | `LIVE_ACTUAL` | `live` |
| Public market data (Yahoo, SEC) | `PUBLIC_OBSERVATION` | any |
| Backtesting | `HISTORICAL_REPLAY` | `research` |

`LIVE_ACTUAL` intelligence is only returned when querying with `environment=live`. A paper strategy cannot accidentally consume live intelligence, and vice versa. `PUBLIC_OBSERVATION` (market regime, catalysts) is shared across all environments — you don't need separate copies.

---

## Step 10 — Fetch ORB candidates from the gap scanner

Instead of running your own gap scan, use the market-data proxy:

```python
def fetch_gap_scanner_candidates() -> list[dict]:
    """Fetch pre-market gap candidates from the TradingView gap scanner."""
    try:
        resp = agi_get("/v1/market-data/gap-scanner")
        return resp.get("candidates", [])
    except Exception:
        return []

# Each candidate includes: symbol, gap_pct, relative_volume, price, sector
```

This is the same data source the deterministic pipeline uses for its pre-market scan. Calling it here means your candidate list and the intelligence records share the same upstream data, which makes the evidence chain complete.

---

## Putting it together — pre-session checklist

```python
# 1. Fetch gap scanner candidates
candidates = fetch_gap_scanner_candidates()

# 2. Publish candidates snapshot (triggers pipeline to rank them)
snapshot_id = publish_candidates(candidates)

# 3. Wait for intelligence (or use cached background poll)
#    The pipeline will fire within ~30s of PIPELINE_ENABLED=true
#    Gate polls in background — no need to wait inline

# 4. At gate decision time (9:28–9:35 AM):
regime  = gate.get_regime()
ranking = gate.get_ranking()

for symbol in [c["symbol"] for c in candidates]:
    allow, reason = gate.should_enter(symbol)
    if allow:
        size = compute_position_size(symbol, entry_price=..., stop_loss=...)
        execute_order(symbol, size)

# 5. After session close:
publish_trade_outcomes(session_date, closed_trades)
```

---

## Multiple strategies on one service

`strategy_id` is just a string. Any strategy works without code changes:

```python
# ORB strategy on paper
STRAT, ENV = "ALT-ORB-01", "paper"

# Momentum strategy on the same service instance
STRAT, ENV = "MOM-SPY-01", "paper"

# Live strategy with strict isolation
STRAT, ENV = "ALT-ORB-01", "live"
```

Each strategy gets its own intelligence namespace, isolated by `strategy_id` + `environment`. Skills produce intelligence tagged with the strategy_id passed at publish time; reads filter by the same tag. Intelligence never leaks between strategies or environments.

---

## Next steps

- [Architecture](../concepts/architecture.md) — understand the two-tier model and why DuckDB is embedded
- [Dashboard Integration](dashboard-integration.md) — add a real-time SSE push stream
- [Configuration](../reference/configuration.md) — set environment variables for production deployment
