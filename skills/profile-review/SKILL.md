---
name: profile-review
description: "After the daily profile check: explain an advisory profile's day — which of the person's rules broke or need a look, which ideas changed, and what to look at next — grounded in the deterministic ProfileCheck and its facts (advisory; never an order)"
version: 2.3.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [alt-agi, trading, investing, profile, advisory]
    related_skills: [altagi-context, profile-copilot]
required_environment_variables: []
---

# Profile review

Read the `altagi-context` skill first. This skill serves any advisory profile — a swing trader,
an income investor, an allocator, an advisor's household. The profile and its deterministic
**ProfileCheck** tell you who the person is and what their rules say today; you explain it.
It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for one advisory profile's `strategy_id`, after that
  session's profile check is stored (the run refuses to start otherwise). The daily
  `altagi-pot-reviews` job begins one per pot in `get_pot_reviews` `due` with
  `begin_run(skill="profile-review", subject=<the strategy_id>)`; a clean check is not due,
  so a quiet day has no run and no message.

## Procedure

1. `get_profile()` — the profile (persona, template, rules) and today's check: every rule and
   open idea with a status (`ok`, `attention`, `breach`, `unknown`), the values and sources the
   check used, and `data_gaps`. The `persona` sets your language: write for that person (a day
   trader, a swing trader, an income investor, an allocator, an advisor), in their terms.
   The pot's `cadence` (in `get_pot_reviews`, the pot's entry) says when it is looked at — a pot
   with a pre-open check already heard about the morning's flags from `pot-preopen`, so lead with
   what changed since.
2. If the check is `clean`, call `report_no_op` citing that read. Nothing else.
3. Otherwise read what explains the results you will write about — `get_snapshot` for the
   book or an idea the check cites, `get_market_data` for the price / filing / calendar behind a
   result, `list_intelligence` for an earlier review — only what you need.
4. `publish_advisory_analysis(analysis_kind="PROFILE_REVIEW", ...)`:
   - `summary`: two or three sentences for this persona — what broke, what needs a look, in
     the person's own terms (a swing trader's invalidation level, an allocator's band, an
     income investor's minimum). Lead with breaches.
   - `observations`: one per result worth the person's attention, citing the get_profile
     evidence id (and any read that explains it). Copy numbers from the cited evidence only.
   - a `plan:drawdown` result (attention) means the person's own trigger was hit: lead with
     it and quote their `drawdown_plan` from the profile verbatim, in quotation marks — their
     words, not yours; add nothing about what to do.
   - `open_questions`: each `unknown` result — the fact that could not be fetched — so the
     person knows what was not checked.
5. `end_run` if the job began with `begin_run`.

## Rules

- Advisory only: never name an order, a size, a strike or a price to trade at. The person
  decides and acts in their own brokerage.
- Explain the person's rules; do not invent new ones or judge the rules themselves.
- `unknown` is never "fine": say what was not checked.
- Read only this profile's records (an advisor may read its household members' checks).

## Limitations

- The check sees what is stored (the book, the ideas) and public facts alt-agi fetched; it
  does not see what the person did not record.
