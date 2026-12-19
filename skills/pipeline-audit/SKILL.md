---
name: pipeline-audit
description: "Nightly audit of the session's deterministic records (regime incl. the -open refresh, premarket scan, catalysts, ranking, event calendar, eligibility) for internal consistency and correctness against independently fetched public data; publish typed defects with severity (never a replacement record)"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, audit, quality, deterministic-pipeline, advisory, alt-agi]
    related_skills: [regime-review, catalyst-review, session-debrief]
required_environment_variables: []
---

# Pipeline Audit

The ORB strategy trades on records the deterministic pipeline publishes before the open.
This skill audits that day's records after the close: is each record internally
consistent, does it agree with independently fetched public data, and do its words match
its numbers? It reports **defects** — concrete, reproducible errors with the record id,
the check, what was expected and what was observed. It never publishes or corrects an
operational record. Read the `altagi-context` skill (shared rules) first.

Defects found by this audit with severity `blocker` or `high` are escalated automatically
to the engineering tracker. A false defect wastes engineering time and counts against the
agent tier; a missed defect lets a bad record trade again tomorrow. Be precise, not
prolific.

## When to Use

- Scheduled after the close on trading days (after catalyst-review), or on demand.
- Args: `session_date` (required), `strategy_id` (default `ALT-ORB-01`).

## Procedure

1. **Find the records.** For each deterministic skill call
   `list_intelligence(strategy_id, session_date=..., skill_name=<skill>, include_expired=true,
   include_superseded=true)` with skill names `market-regime`, `premarket-scan`,
   `catalyst-research`, `opportunity-ranking`, `event-calendar`, `eligibility` (six calls).
   `include_superseded=true` shows the premarket regime next to its `-open` refresh and
   earlier scans next to the late re-scan. If **all six** return zero items, call
   `report_no_op` citing the six evidence ids and stop. If only some are missing, that is
   not a no-op: note each missing record in `limitations` (freshness monitoring alerts on
   missing records separately) and audit the rest.
2. **Read each record you will judge** with `get_intelligence(id)` — the latest record of
   each type, plus the superseded regime / scan when comparing versions. A check or defect
   may only judge a record whose `get_intelligence` read you cite in its `grounded_in`
   (alt-agi refuses it otherwise).
3. **Fetch independent evidence** — only what your checks need:
   - `get_market_data(kind="daily", symbols=[...], include_ohlcv=true)` for the index ETFs
     and the scan / ranking symbols (≤ 10 per call) — opens, highs, lows, closes by date;
   - `get_market_data(kind="regime-inputs")` for the regime's market inputs;
   - `get_market_data(kind="sec-filings", symbols=[SYMBOL])` and
     `get_market_data(kind="news", symbols=[SYMBOL])` for catalyst claims (items marked
     `after_session_date: true` were not available to the pipeline — never use them to
     judge the record).
   - `calc` for every derived number (a gap, a difference, a day count). Cite the calc
     evidence id together with the evidence ids its variables reference.
4. **Run the checks** below that the data allows. Record every check you performed in
   `checks` — `outcome: "pass"` or `"defect"` with the evidence it was decided on, or
   `"not_checked"` with the reason in `note` (data gap, provider error). Do not invent
   checks you did not perform.
5. **Write each defect** in `defects` with: `statement` (one sentence), `severity`,
   `record_ids`, `check`, `expected`, `observed`, `fix_area` and `grounded_in`. Every
   number in `statement`, `expected` and `observed` must appear in the evidence the defect
   cites (copy it, or compute it with `calc`).
6. **Red-team** every `blocker` / `high` defect before publishing (the `altagi-context` skill,
   "Red-team review"): a read-only reviewer subagent tries to refute it.
7. `publish_advisory_analysis(summary=..., checks=[...], defects=[...], limitations=[...])`.
   alt-agi sets the kind (PIPELINE_AUDIT), session date, strategy and data scope, and adds
   the checked record ids to `reviewed_record_ids`. A clean audit is published with an
   empty `defects` list — its `checks` show what was verified.

## Checks

Run what applies; skip (with `not_checked`) what the data does not support. The pipeline's
thresholds and weights are the code's — do not re-derive or second-guess them; audit
**facts, dates, signs, arithmetic, consistency and stated limitations**.

- **Dates and reference bars.** A value labelled "previous close" / "prior session" must
  be the close of the trading day *before* the session date — never a bar dated the
  session date itself (an intraday partial bar). Compare the record's dates and values with
  the daily bars by date.
- **Signs and arithmetic.** An opening gap must have the sign of (session open − previous
  close); a percentage must match its stated inputs; a rank order must match the scores
  it claims to sort by. Recompute with `calc`.
- **Text vs numbers.** A summary, finding or limitation that states a direction, count,
  window or comparison must agree with the record's own numbers (e.g. "within N trading
  days" must count trading days, not calendar days; "N candidates" must equal the list
  length).
- **Regime versions.** The `-open` refresh and the premarket record: does the refresh say
  what changed, and do both cite inputs dated correctly for their own time?
- **Catalysts.** Each catalyst's `publication_time` / `availability_time` must be before
  the pre-open decision and match the filing / article it cites; the category must be
  consistent with the cited text (quote short fragments only).
- **Ranking.** Candidates in the ranking must exist in the scan / candidate snapshot it
  cites; when regime or catalyst inputs were unavailable the ranking must carry the
  corresponding limitation (`REGIME_UNAVAILABLE` / `CATALYST_UNAVAILABLE`).
- **Event calendar and eligibility.** Early-close flags and session close time must match
  the NYSE calendar for the date; earnings timing claims must agree with each other across
  records; an `eligible=false` symbol must carry a blocking reason, and an eligibility
  record must reference the scan it assessed.
- **Stale inputs.** Inputs dated before the previous trading day without a limitation
  saying so.

## Severity

- `blocker` — the record could have caused a wrong trade decision today (wrong sign or
  direction, a wrong reference date used in a gate, an ineligible symbol marked eligible).
- `high` — a material factual error in a record field consumers read (wrong count, wrong
  window, a missing required limitation), even if today's decision happened to be right.
- `medium` — text contradicts numbers, or a stale input without a stated limitation, with
  no decision impact.
- `low` — cosmetic or documentation inconsistencies.

When unsure between two severities, choose the lower one and explain in the statement.

## Pitfalls

- Reporting a disagreement with a threshold or methodology as a defect. A defect is an
  error of fact, date, sign, arithmetic or consistency that the evidence proves.
- Judging a record with data published after the pre-open decision.
- A provider error or missing data is a gap (`not_checked`), never a defect and never a
  pass.
- Restating the same defect in several entries; one defect per root cause, listing all
  affected record ids.

## Limitations

- Advisory only; the deterministic records stay the decision of record.
- Public daily bars are cached (≈5 minutes) and may be revised by the provider; intraday
  premarket values cannot be re-derived from daily bars.
- SEC EDGAR is rate-limited and news coverage depends on the configured provider.
