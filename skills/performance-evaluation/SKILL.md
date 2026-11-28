---
name: performance-evaluation
description: "Calculate ALT-ORB-01 closed-trade performance statistics: win rate, expectancy, profit factor, drawdown. Load when asked to evaluate trading performance, calculate metrics, or publish a performance assessment for a session or period."
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, performance, win-rate, expectancy, drawdown, ALT-ORB-01]
    category: finance
    related_skills: [execution-analysis, strategy-optimization]
---

# Performance Evaluation

Calculate authoritative closed-trade performance statistics from the PERFORMANCE
snapshot. Distinguishes actual Paper results from simulated/replay results.
Unknown costs remain null — never imputed as zero.

**Do not mix PAPER_ACTUAL and HISTORICAL_REPLAY outcomes in a single record.**

## When to Use

Load this skill when:
- A PERFORMANCE snapshot is available after a session or over a period.
- Asked to evaluate trading performance, calculate metrics, or assess results.
- Preparing inputs for strategy-optimization or quantitative-research skills.

Skip when:
- No PERFORMANCE snapshot exists.
- Already ran and a valid performance record exists for this period.

## Prerequisites

- A PERFORMANCE snapshot in the intelligence store with closed trade records.

## Available Tools

| MCP Tool | Purpose |
|---|---|
| `httpx call to /v1/list_snapshots` | Find PERFORMANCE snapshot |
| `httpx call to /v1/get_snapshot` | Load closed trades and equity curve |
| `httpx call to /v1/calculate_performance_metrics` | Compute all statistics |
| `httpx call to /v1/publish_intelligence` | Store the performance evaluation record |

## Procedure

1. **Load PERFORMANCE snapshot** — call `httpx call to /v1/list_snapshots` with
   `snapshot_type=PERFORMANCE`. Confirm source_type (PAPER_ACTUAL vs HISTORICAL_REPLAY).

2. **Call `httpx call to /v1/calculate_performance_metrics`** with:
   - `trades`: closed trade list with gross_pnl and costs_known per trade
   - `equity_curve`: equity observations for drawdown
   - `equity_start`, `equity_end`, `deposits`, `withdrawals` for modified Dietz

3. **Record results**:
   - win_count, loss_count, breakeven_count
   - gross_realized_pnl (always computed)
   - net_realized_pnl: null unless all_costs_known=True
   - avg_win, avg_loss: null if no wins/losses (not zero)
   - win_rate = wins / total; null if 0 trades
   - expectancy_gross = gross_total / total; null if 0 trades
   - profit_factor = sum_wins / |sum_losses|; null if no losses
   - max_drawdown from equity curve; null if < 2 equity observations
   - modified_dietz_return; null if equity_start=0

4. **Publish intelligence** — call `httpx call to /v1/publish_intelligence` with:
   - `skill_name`: `performance-evaluation`
   - `typed_output_type`: `PerformanceEvaluation`
   - source_type must match the PERFORMANCE snapshot

## Expected Values (from mandate §21)

| Trades | Gross P&L | Win Rate | Expectancy | Profit Factor |
|---|---|---|---|---|
| +100, -50, +75, -25 | 100 | 50% | 25 | 175/75 ≈ 2.333 |

| Equity Curve | Max Drawdown |
|---|---|
| 100000, 105000, 94500, 110000 | 10% (105000→94500) |

## Missing-Data Behavior

- Zero trades → all rate/ratio metrics null with reason "no_trades".
- Unknown costs → net_realized_pnl=null; all_costs_known=False.
- Single equity observation → max_drawdown=null.
- Zero equity_start → modified_dietz_return=null.

## Pitfalls

- Profit factor is undefined when there are no losing trades — report null, not infinity.
- Do not mix Paper actual and replay outcomes.
- Expectancy uses gross P&L when net is unavailable — label accordingly.

## Limitations

- Does not mix PAPER_ACTUAL and HISTORICAL_REPLAY outcomes in a single record.
- Net P&L is null when any trade has costs_known=False — costs are never imputed.
- Maximum drawdown requires at least 2 equity observations.
- Modified Dietz return is undefined when starting equity is zero.
