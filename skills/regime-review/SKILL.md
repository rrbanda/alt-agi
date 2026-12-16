---
name: regime-review
description: "Explain and review the deterministic market-regime record for a session against public market data; publish an advisory review (never a replacement regime)"
version: 1.0.0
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
`MarketRegimeAssessment`. Read `skills/_shared/context.md` first.

## When to Use

- On demand, or as part of a debrief, when someone asks why the regime was
  classified as it was or whether it held up during the session.
- Args: `session_date` (required), `strategy_id` (default `ALT-ORB-01`).

## Procedure

1. `list_intelligence(strategy_id, session_date=..., skill_name="market-regime",
   include_expired=true)`. If there is none, publish nothing and say so.
2. `get_intelligence(id)` for the latest record. Read `findings`, `metrics`,
   `limitations` and `typed_output` as written; the classification rules are the
   code's, not yours — do not restate thresholds.
3. `get_market_data(kind="regime-inputs")` and, if useful,
   `get_market_data(kind="daily", symbols=[...])` to see how the session evolved.
4. Write observations: what the record said, what the data later showed, each
   grounded in the record id or the data source. Put any disagreement in
   `disagreements` with evidence.
5. `publish_advisory_analysis(skill_name="regime-review", analysis_kind="REGIME_REVIEW",
   data_scope="public", session_date=..., reviewed_record_ids=[<record id>], ...)`.

## Pitfalls

- Publishing your own regime label as if it were the operational one.
- Labelling the review `paper` — it uses public data only (`data_scope="public"`).

## Limitations

- Advisory only; the deterministic record stays the decision of record.
- Daily/regime inputs are cached public data (≈5 minutes) and may lag.
