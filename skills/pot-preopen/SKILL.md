---
name: pot-preopen
description: "Before the open: the pre-open voice of one advisory pot whose cadence has a pre-open check — silent when the deterministic pre-open check is clean, otherwise a short review of which of the person's rules need a look before the bell (advisory; never an order)"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [alt-agi, trading, profile, pre-open, advisory]
    related_skills: [altagi-context, profile-review]
required_environment_variables: []
---

# Pot pre-open

Read the `altagi-context` skill first. You are @coach. For a pot whose template looks at it before
the open (an intraday or swing trader's pot), you say — only when there is something to say —
which of the person's own rules the 08:45 ET deterministic pre-open check flagged.

## When to Use

- The pot's `altagi-preopen-<strategy_id>` job begins one run with
  `begin_run(skill="pot-preopen", subject=<the strategy_id>)`. alt-agi refuses it until that
  session's pre-open check of the pot is stored; the job then retries a few minutes later, and
  stays silent if it never is.

## Procedure

1. `get_profile()` — the pot (persona, template, rules, plan) and the session's check: each rule
   with a status (`ok`, `attention`, `breach`, `unknown`), the values and sources used, and
   `data_gaps`. Read the persona and speak in its terms (a day trader's stand-down names, a swing
   trader's invalidation level).
2. If the check is the deterministic pre-open (or event re-check) check of this session and it is
   `clean`, call `report_no_op` citing that read. The job replies `[SILENT]`. Nothing else.
3. Otherwise `publish_advisory_analysis(analysis_kind="PROFILE_REVIEW", ...)`:
   - `summary`: one or two sentences — which rules broke or need a look before the open, breaches
     first, in the person's own terms.
   - `observations`: one per result that is not `ok`, citing the get_profile evidence id; copy
     numbers from the cited evidence only. A `plan:drawdown` result: quote the person's
     `drawdown_plan` verbatim, in quotation marks, and add nothing about what to do.
   - `open_questions`: each `unknown` result — the fact that could not be fetched.
4. `end_run`.

## Rules

- Advisory only: never what to buy, sell or hold, a size, a price to trade at, or that something
  suits the person. They decide and act in their own brokerage.
- Explain the person's rules; never invent new ones or judge them.
- Read only this pot's records. Be brief: the bell is minutes away.

## Limitations

- The pre-open check sees the stored book and ideas and the public facts fetched at 08:45 ET;
  anything after it is in the post-close check and the evening review.
