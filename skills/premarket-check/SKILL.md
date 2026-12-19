---
name: premarket-check
description: "Before the open on trading days: check the morning's deterministic records (premarket regime, premarket scan, event calendar, eligibility) for freshness, internal consistency and agreement with public data, and publish typed defects the same day — advisory only, the worker never reads it"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [alt-agi, trading, audit, premarket, advisory]
    related_skills: [pipeline-audit, altagi-context]
required_environment_variables: []
---

# Premarket Check

The pipeline publishes the premarket records between 08:00 and 09:28 ET; the ORB worker
freezes its universe at ~09:25. The nightly pipeline audit finds defects after the session
they affected. This check runs at ~08:50 ET so a human can see a bad record **before the
open**. It is advisory: the worker never reads agent output, and you never publish or
correct an operational record. Read the `altagi-context` skill (shared rules) first.

Defects with severity `blocker` or `high` are escalated automatically to the engineering
tracker, exactly like pipeline-audit defects. Be precise, not prolific.

## When to Use

- The Hermes cron job `altagi-premarket-check`, ~08:50 ET on trading days.
- On demand before the open (`session_date` = today).

## Procedure

1. `begin_run(skill="premarket-check", label=<job name>)` (harness jobs). Stop on a refusal.
2. `get_ops_status()` — which expected premarket records are OK / LATE / MISSING /
   DEGRADED so far, and whether the pipeline reports errors. A record that is not due yet
   is not a defect.
3. For `market-regime`, `premarket-scan`, `event-calendar` and `eligibility`:
   `list_intelligence(strategy_id, session_date=..., skill_name=<skill>, include_expired=true,
   include_superseded=true)`, then `get_intelligence(id)` on the latest record of each.
   If none exists yet, record each as `not_checked` with the freshness status as the reason.
4. Independent evidence, only what your checks need:
   - `get_market_data(kind="regime-inputs")` and `get_market_data(kind="daily", ...)` for
     the index ETFs and scan symbols (prior-session closes);
   - `get_market_data(kind="event-calendar")` / `get_market_data(kind="eligibility")` for
     the live view of today's events and tradability;
   - `calc` for every derived number.
5. Checks (as in pipeline-audit, premarket subset): prior-session reference bars (never a
   bar dated the session itself), gap arithmetic and signs, scan symbols present in the
   eligibility assessment, halted / split symbols marked ineligible, event-calendar
   entries for today, the regime's words vs. its numbers, stated limitations vs. data
   errors.
6. **Red-team** every `blocker` / `high` defect (the `altagi-context` skill, "Red-team review").
7. `publish_advisory_analysis(analysis_kind="PREMARKET_CHECK", summary=..., checks=[...],
   defects=[...], limitations=[...])` — the summary leads with what a human should look at
   before 09:25 ET. A clean check publishes an empty `defects` list.
8. `end_run()`.

## Limitations

- Runs before the session: intraday bars and the opening range do not exist yet.
- Records may still be published after the check; the freshness checks say what was due.
- Same defect rules as pipeline-audit: every number grounded in cited evidence.
