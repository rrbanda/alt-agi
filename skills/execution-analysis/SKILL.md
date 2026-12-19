---
name: execution-analysis
description: "Analyse execution quality for a session (fills, slippage, rejections) from the EXECUTIONS snapshot and publish an ExecutionAnalysis"
version: 2.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, execution, slippage, fills, advisory, alt-agi]
    related_skills: [session-debrief, performance-evaluation]
required_environment_variables: []
---

# Execution Analysis

Read the `altagi-context` skill (shared rules) first.

## When to Use

- After the close, or on demand, for one session's order executions.
- Args: `session_date` (required), `strategy_id` (default `ALT-ORB-01`),
  `environment` (default `paper`).

## Procedure

1. `list_snapshots(snapshot_type="EXECUTIONS", session_date=..., environment=...)`.
   No snapshot → `report_no_op` (step 4). A snapshot with zero orders is a valid
   no-trade session: still publish, stating that no orders were placed.
2. `get_execution_analytics(executions_snapshot_id)` — the metrics (fill ratio,
   adverse slippage, rejections, cancellations) are computed by alt-agi; copy them,
   do not recompute.
3. Optionally `get_snapshot(executions_snapshot_id)` to look at individual orders
   (status, timestamps) for observations such as late fills or repeated rejections.
4. Publish with `publish_execution_analysis(summary=..., analytics_evidence_id=<the
   evidence_id of the get_execution_analytics result>, limitations=[...])`. alt-agi
   copies every number of the `ExecutionAnalysis` from that recorded output (you never
   type them) and sets the session date, strategy and environment from the run.
   If there is no EXECUTIONS snapshot for the date, call `report_no_op` with the
   evidence id of the zero-row `list_snapshots("EXECUTIONS", session_date)` read.

## Pitfalls

- Inventing reference prices: slippage is only meaningful where the snapshot has them;
  otherwise say slippage is unavailable.
- Mixing paper and live executions — use the run's `environment` only.

## Limitations

- Execution data comes from the backend import; a partial snapshot (completeness
  PARTIAL) limits conclusions — copy its completeness into `limitations`.
- Advisory only; nothing here changes order routing or sizing.
