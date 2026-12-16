---
name: portfolio-analysis
description: "Analyse account exposure and concentration from a PORTFOLIO snapshot and publish an advisory portfolio analysis"
version: 2.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, portfolio, exposure, concentration, advisory, alt-agi]
    related_skills: [session-debrief, performance-evaluation]
required_environment_variables: []
---

# Portfolio Analysis

Read `skills/_shared/context.md` first.

## When to Use

- On demand, or after the close, to review exposure and concentration.
- Args: `environment` (default `paper`), optional `session_date`,
  `strategy_id` (default `ALT-ORB-01`).

## Procedure

1. `list_snapshots(snapshot_type="PORTFOLIO", environment=..., session_date=...)`;
   take the latest. None → publish nothing and say so.
2. `get_portfolio_analytics(portfolio_snapshot_id)` for gross/net exposure, position
   weights and max concentration (computed by alt-agi — copy, do not recompute).
3. `get_snapshot(portfolio_snapshot_id)` to separate strategy-owned positions
   (`strategy_owned`) from unrelated holdings and to read `completeness`.
4. Write observations (exposure, concentration, unrelated holdings, open positions
   after the close for an intraday strategy) grounded in the snapshot id.
5. `publish_advisory_analysis(skill_name="portfolio-analysis",
   analysis_kind="PORTFOLIO_ANALYSIS", data_scope=<environment>,
   input_snapshot_ids=[snapshot id], ...)`.

## Pitfalls

- Treating unrelated holdings as strategy risk; keep them separate.
- Ignoring `completeness: PARTIAL` — put it in `limitations`.

## Limitations

- Snapshot is point-in-time; intraday exposure peaks are not visible.
- Advisory only; nothing here changes positions or limits.
