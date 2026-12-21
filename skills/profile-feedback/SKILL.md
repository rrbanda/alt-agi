---
name: profile-feedback
description: "Monthly targeted feedback on one advisory pot from its own records — rule adherence and what breaking a rule cost, how long winners vs losers were held, turnover — as numbers and questions for the person, never advice"
version: 1.3.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [alt-agi, investing, trading, profile, feedback, advisory]
    related_skills: [altagi-context, profile-review]
required_environment_variables: []
---

# Profile feedback

Read the `altagi-context` skill first. Once a month, for one advisory pot, you turn its own
records into targeted feedback: not a performance report, but what the person's habits look
like against the rules they wrote.

## When to Use

- The daily `altagi-pot-reviews` job, on the month's first session (`get_pot_reviews`
  `feedback_due`), begins one run per pot with
  `begin_run(skill="profile-feedback", subject=<the strategy_id>)`.

## Procedure

1. `get_profile()` — the person's rules and plan, in their words, and the `persona`: write the
   feedback in that persona's language (a trader's trips and stops, an investor's holdings and
   bands). The pot's `cadence` (in `get_pot_reviews`, the pot's entry) says how often it is looked
   at: match the feedback's grain to it (a pot with a pre-open check trades often, a long-term pot
   rarely — few trips are said to be few).
2. `get_habits(strategy_id=<the run's strategy_id>, window_days=21)` — round trips, holding
   time of winners vs losers, the disposition ratio (`pgr_to_plr` > 1: gains were taken more
   readily than losses), attention buys (bought the day the name was on the premarket gap
   scan, and how those trips did vs the others), turnover, per-rule results while breached vs not, and what was not
   measured.
3. If `holding.trips` is 0 and `turnover.fills` is 0, call `report_no_op` citing the
   get_habits read. Nothing else.
4. Otherwise `publish_advisory_analysis(analysis_kind="PROFILE_FEEDBACK", ...)`:
   - `summary`: two or three sentences — the one or two patterns that matter most, as
     facts with their numbers (a rule broken while holding and what those trips returned;
     losers held longer than winners).
   - `observations`: one per pattern, citing the get_habits evidence id (and get_profile
     when you quote a rule — in quotation marks, their words).
   - `open_questions`: a question for the person per pattern ("losers were held about
     twice as long as winners — does that match how it felt?") and each `not_measured` item.
5. `end_run`.

## Rules

- Advisory only: never what to buy, sell or hold, a size, or a new rule. Numbers and
  questions; the person draws the conclusion.
- Copy numbers only from the cited reads. A pattern from fewer than five trips is said to
  be few trips.
- Read only this pot's records.

## Limitations

- Sees only what was recorded in the pot's book and checks; costs are not measured and
  buys on days without a stored scan are not classified (`not_measured`).
