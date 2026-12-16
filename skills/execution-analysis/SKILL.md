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

Read `skills/_shared/context.md` first.

## When to Use

- After the close, or on demand, for one session's order executions.
- Args: `session_date` (required), `strategy_id` (default `ALT-ORB-01`),
  `environment` (default `paper`).

## Procedure

1. `list_snapshots(snapshot_type="EXECUTIONS", session_date=..., environment=...)`.
   No snapshot → publish nothing and say so. A snapshot with zero orders is a valid
   no-trade session: still publish, stating that no orders were placed.
2. `get_execution_analytics(executions_snapshot_id)` — the metrics (fill ratio,
   adverse slippage, rejections, cancellations) are computed by alt-agi; copy them,
   do not recompute.
3. Optionally `get_snapshot(executions_snapshot_id)` to look at individual orders
   (status, timestamps) for observations such as late fills or repeated rejections.
4. Publish with `publish_execution_analysis(session_date, summary, analysis={...},
   data_scope=<environment>, input_snapshot_ids=[snapshot id], evidence=[...])`.
   `analysis` is the `ExecutionAnalysis` typed output: populate it from the
   analytics result and the snapshot id; the server validates it against the
   contract and returns field-level errors — fix and retry once if it rejects.
   If the server answers `Unsupported typed_output_type: 'ExecutionAnalysis'`, this
   deployment predates the contract: publish the same content with
   `publish_advisory_analysis(skill_name="execution-analysis",
   analysis_kind="EXECUTION_ANALYSIS", ...)` instead.

## Pitfalls

- Inventing reference prices: slippage is only meaningful where the snapshot has them;
  otherwise say slippage is unavailable.
- Mixing paper and live executions — use the run's `environment` only.

## Limitations

- Execution data comes from the backend import; a partial snapshot (completeness
  PARTIAL) limits conclusions — copy its completeness into `limitations`.
- Advisory only; nothing here changes order routing or sizing.
