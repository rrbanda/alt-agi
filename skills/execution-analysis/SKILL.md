---
name: execution-analysis
description: "Analyze ALT-ORB-01 execution quality: fill ratios, signed slippage, latency, rejections, partial fills. Load when asked to review execution quality, check slippage, or publish an execution analysis for a completed session."
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, execution, slippage, fill-ratio, latency, ALT-ORB-01]
    category: finance
    related_skills: [portfolio-analysis, performance-evaluation]
---

# Execution Analysis

Analyze actual ALT-ORB-01 execution quality from the EXECUTIONS snapshot.
Computes fill ratios, signed adverse slippage (buy: fill > reference price =
adverse; sell: fill < reference price = adverse), submission latency,
cancellations, and rejections.

**Does not submit corrective orders. A no-trade session is not an execution
failure unless signals fired but filled at zero.**

## When to Use

Load this skill when:
- An EXECUTIONS snapshot is available after a session closes.
- Asked to review execution quality, check slippage, or audit fills.
- Running post-session analysis alongside performance-evaluation.

Skip when:
- No EXECUTIONS snapshot exists.
- Already ran and a valid execution analysis record exists for this session.

## Prerequisites

- An EXECUTIONS snapshot in the intelligence store.
- Optionally, the CANDIDATES snapshot (provides OR high as reference price).

## Available Tools

| MCP Tool | Purpose |
|---|---|
| `httpx call to /v1/list_snapshots` | Find EXECUTIONS and CANDIDATES snapshots |
| `httpx call to /v1/get_snapshot` | Load order records and reference prices |
| `httpx call to /v1/calculate_execution_metrics` | Compute fill ratios, slippage, latency |
| `httpx call to /v1/publish_intelligence` | Store the execution analysis record |

## Procedure

1. **Load EXECUTIONS snapshot** — call `httpx call to /v1/list_snapshots` with
   `snapshot_type=EXECUTIONS`. Note completeness flag.

2. **Load reference prices** — optionally load CANDIDATES snapshot to get OR
   high per symbol (used as buy reference price).

3. **Call `httpx call to /v1/calculate_execution_metrics`** with order records.
   Use **cumulative** `filled_qty` from each order — never sum incremental fills
   independently.

4. **Compute per-order metrics**:
   - fill_ratio = cumulative_filled / requested (NaN if requested=0)
   - slippage_bps: BUY adverse = fill > reference; SELL adverse = fill < reference.
     Both are reported as positive bps when adverse.
   - latency = submitted_at → filled_at in seconds (null if either timestamp missing)

5. **Classify outcomes**: FILLED / PARTIALLY_FILLED / REJECTED / CANCELLED.

6. **No-trade session** — if no orders exist, report zero metrics. Distinguish
   "no orders" from "orders placed but all rejected/cancelled."

7. **Publish intelligence** — call `httpx call to /v1/publish_intelligence` with:
   - `skill_name`: `execution-analysis`
   - Aggregate and per-order metrics
   - Completeness flags from EXECUTIONS snapshot

## Missing-Data Behavior

- Reference price unavailable → slippage reported as null per order.
- Null submitted_at or filled_at → latency=null for that order.
- No orders → all aggregate metrics = 0; no_trade=True.

## Pitfalls

- **Never sum incremental fill amounts** — use the broker's cumulative_qty.
- Partial fills may reflect market conditions, not execution deficiency.
- Do not classify a no-trade session as an execution failure without signal evidence.

## Limitations

- Slippage measured against OR high (entry reference), not mid-market.
- Latency reflects system-to-broker round trip, not market latency.
- Cost estimates are null unless the EXECUTIONS snapshot includes them.
