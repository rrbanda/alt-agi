---
name: regime-review
description: "Explain and review the deterministic market-regime record for a session against public market data; publish an advisory review (never a replacement regime)"
version: 1.1.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, market-regime, review, advisory, alt-agi]
    related_skills: [session-debrief, catalyst-review]
required_environment_variables: []
---

# Regime Review

Replaces the retired `market-regime` agent skill. The market regime the ORB strategy
uses is produced deterministically by alt-agi before the open; this skill explains
that record and checks it against public data. It never publishes a
`MarketRegimeAssessment`. Read the `altagi-context` skill (shared rules) first.

## When to Use

- On demand, or as part of a debrief, when someone asks why the regime was
  classified as it was or whether it held up during the session.
- Args: `session_date` (required), `strategy_id` (default `ALT-ORB-01`).

## Procedure

1. `list_intelligence(strategy_id, session_date=..., skill_name="market-regime",
   include_expired=true)`. If it returns zero items, call `report_no_op` with that
   read's evidence id and a one-line reason, and stop (a provider error is not zero
   items — see Gaps in the `altagi-context` skill).
2. `get_intelligence(id)` for the latest record. Read `findings`, `metrics`,
   `limitations` and `typed_output` as written; the classification rules are the
   code's, not yours — do not restate thresholds.
3. `get_market_data(kind="regime-inputs")` and, if useful,
   `get_market_data(kind="daily", symbols=[...])` to see how the session evolved.
4. Write observations: what the record said, what the data later showed. Ground each
   one ONLY in `ev_…` evidence ids returned by the reads above (the `get_intelligence`
   read of the record, the `get_market_data` reads) — never a record id or a provider
   name. Put the record id in `reviewed_record_ids`. Put any disagreement in
   `disagreements` with evidence. Numbers you write must appear in the evidence cited.
5. `publish_advisory_analysis(summary=..., reviewed_record_ids=[<record id>], ...)`.
   alt-agi sets the kind (REGIME_REVIEW), session date and strategy from the run, and
   labels the record `public` only when every cited evidence id is public data.

## Pitfalls

- Publishing your own regime label as if it were the operational one.
- Citing paper-account data (executions, the debrief) — the review is then labelled
  with the run's account environment instead of public.

## Limitations

- Advisory only; the deterministic record stays the decision of record.
- Daily/regime inputs are cached public data (≈5 minutes) and may lag.
