---
name: execution-analysis
version: 1.0.0
skill_id: ALT-AGI-SKILL-05
output_type: ExecutionAnalysis
---

# Skill: execution-analysis

## Purpose

Analyze actual execution quality: fill ratios, signed slippage, latency, rejections,
partial fills, cancellations, and broker/ledger discrepancies.
Does not submit corrective orders. Does not interpret no-trade sessions as failures.

## Invocation conditions

- Run post-session after EXECUTIONS snapshot is available.
- Requires EXECUTIONS snapshot with available_at ≤ as_of.

## Required inputs

| Field | Source | Notes |
|---|---|---|
| orders | EXECUTIONS snapshot | Broker order records with cumulative filled_qty |
| session_date | SESSION snapshot | Used to bound temporal filter |
| reference_prices | CANDIDATES snapshot | OR high used as entry reference price |

## Available tools (implemented)

- `analytics.execution.slippage_bps` — signed adverse slippage in basis points
- `analytics.execution.fill_ratio` — filled / requested
- `analytics.execution.execution_latency_seconds` — submit-to-fill latency
- `analytics.execution.cumulative_fill` — broker cumulative qty (not incremental)
- `analytics.execution.order_outcome_summary` — aggregate metrics
- `API: POST /v1/analytics/execution` — full execution analytics

## Deterministic analytical procedure

1. Load EXECUTIONS snapshot; verify completeness flag.
2. For each order, use cumulative filled_qty (not incremental fills).
3. Compute signed slippage per filled order against OR high reference price.
   - BUY: adverse = fill_price > reference; positive slippage = adverse.
   - SELL: adverse = fill_price < reference; positive slippage = adverse.
4. Compute fill_ratio = cumulative_filled / requested.
5. Compute submission-to-fill latency.
6. Classify outcomes: FILLED, PARTIALLY_FILLED, REJECTED, CANCELLED.
7. Check for broker/ledger discrepancies if both EXECUTIONS and PORTFOLIO snapshots available.
8. Flag session as no-trade only if no signals fired — do not classify as execution failure.
9. Publish execution summary with per-order metrics and aggregate statistics.

## Evidence requirements

- Each metric must reference the EXECUTIONS snapshot as evidence.
- Reference prices must reference CANDIDATES snapshot.
- Discrepancies must reference both EXECUTIONS and PORTFOLIO.

## Structured output contract

```json
{
  "total_orders": 1,
  "filled": 1,
  "partially_filled": 0,
  "rejected": 0,
  "cancelled": 0,
  "fill_ratio_mean": "1.00",
  "avg_adverse_slippage_bps": "5.71",
  "no_fill_rate": "0.00",
  "per_order": [
    {
      "order_id": "fixture-order-001",
      "symbol": "AAPL",
      "fill_ratio": "1.00",
      "slippage_bps": "5.71",
      "latency_seconds": "1.0"
    }
  ]
}
```

## Missing-data handling

- No orders in session → report zero metrics; do not flag as failure.
- Reference price unavailable → slippage reported as null.
- submitted_at or filled_at null → latency reported as null.

## Limitations

- Slippage measured against OR high (entry reference), not mid-market.
- Latency reflects system-to-broker round trip, not market latency.
- Partial fills may reflect market conditions, not execution deficiency.
- Does not distinguish intentional cancellations from unexpected cancellations.
