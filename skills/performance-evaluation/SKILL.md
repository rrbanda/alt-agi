---
name: performance-evaluation
version: 1.0.0
skill_id: ALT-AGI-SKILL-06
output_type: PerformanceEvaluation
---

# Skill: performance-evaluation

## Purpose

Calculate authoritative closed-trade performance statistics.
Distinguishes actual Paper results from simulated/replay results.
Unknown costs remain unknown — never imputed as zero.

## Invocation conditions

- Run post-session or post-period with PERFORMANCE snapshot available.
- Requires PERFORMANCE snapshot with available_at ≤ as_of.

## Required inputs

| Field | Source | Notes |
|---|---|---|
| closed_trades | PERFORMANCE snapshot | List with gross_pnl, net_pnl, costs_known |
| equity_curve | PERFORMANCE snapshot | Equity observations for drawdown |
| equity_start/end | PERFORMANCE snapshot | For modified Dietz return |
| deposits/withdrawals | PERFORMANCE snapshot | External cash flows |
| source_type | PERFORMANCE snapshot | PAPER_ACTUAL or HISTORICAL_REPLAY etc. |

## Available tools (implemented)

- `analytics.performance.trade_statistics` — win/loss/expectancy/profit_factor
- `analytics.performance.maximum_drawdown` — peak-to-trough drawdown
- `analytics.performance.cash_flow_aware_return` — modified Dietz return
- `API: POST /v1/analytics/performance` — full pipeline

## Deterministic analytical procedure

1. Load PERFORMANCE snapshot; verify source_type matches expected (PAPER_ACTUAL).
2. For each closed trade, record gross_pnl and costs_known.
3. Compute: win_count, loss_count, breakeven_count.
4. Compute gross_realized_pnl = sum(gross_pnl).
5. Compute net_realized_pnl only if all_costs_known=True; else report null.
6. Compute avg_win, avg_loss from positive/negative gross_pnl respectively.
   Report null if no wins or no losses (not zero).
7. Compute win_rate = wins / total.
8. Compute expectancy_gross = gross_realized_pnl / total.
9. Compute profit_factor = sum_wins / |sum_losses|. Null if no losses.
10. Compute maximum drawdown from equity_curve.
11. Compute modified Dietz return if equity_start and equity_end available.
12. Publish PerformanceEvaluation with all defined/null metrics.

## Evidence requirements

- Cite PERFORMANCE snapshot_id.
- Distinguish PAPER_ACTUAL vs HISTORICAL_REPLAY in evidence source field.

## Structured output contract

```json
{
  "source_type": "PAPER_ACTUAL",
  "closed_trade_count": 4,
  "win_count": 2,
  "loss_count": 2,
  "breakeven_count": 0,
  "gross_realized_pnl": "100.00",
  "net_realized_pnl": null,
  "avg_win_gross": "87.50",
  "avg_loss_gross": "-37.50",
  "win_rate": "0.50",
  "expectancy_gross": "25.00",
  "profit_factor": "2.333",
  "max_drawdown": null,
  "modified_dietz_return": null,
  "all_costs_known": false
}
```

## Missing-data handling

- Zero trades → all rate/ratio metrics null with reason "no_trades".
- Unknown costs → net_realized_pnl=null; never impute zero costs.
- Single equity observation → max_drawdown=null ("insufficient_equity_curve").
- Zero equity_start → modified_dietz_return=null ("zero_starting_equity").

## Limitations

- Does not mix PAPER_ACTUAL and HISTORICAL_REPLAY outcomes in a single record.
- Profit factor undefined when there are no losing trades — report null, not infinity.
- Expectancy uses gross P&L when net is unavailable; label accordingly.
