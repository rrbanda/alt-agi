---
id: "0004"
title: "Agent office: persona cadence, pre-open check, event re-checks, pot channels"
status: approved
areas:
  - alt_agi/contracts/profile.py
  - alt_agi/services/profile_checks.py
  - alt_agi/services/pot_changes.py
  - alt_agi/services/pot_reviews.py
  - alt_agi/scheduler/jobs.py
  - alt_agi/api/profiles.py
  - alt_agi/api/persons.py
  - alt_agi/config/roles.py
  - alt_agi/api/auth.py
contracts:
  - api
done_when:
  - tests/integration/test_persona_cadence.py::test_every_template_declares_a_cadence
  - tests/integration/test_persona_cadence.py::test_the_pre_open_check_covers_intraday_pots_only
  - tests/integration/test_persona_cadence.py::test_a_reported_fill_that_breaks_the_loss_limit_says_so_on_the_card
  - tests/integration/test_persona_cadence.py::test_pot_reviews_list_what_is_due_by_cadence
  - tests/integration/test_persona_cadence.py::test_the_bridge_records_a_pot_channel_and_nobody_else_can
non_goals:
  - creating Mattermost channels (alt-infra I3)
  - the per-pot cron jobs themselves (spec 0002)
---

# 0004 — Persona cadence (spec 0001 tasks C1–C4)

## Problem and evidence
- All 12 advisory templates get one 18:05 review. That is too late for day traders (stand-down
  names, macro blackout and loss limit matter before the open and on each fill) and too often for
  long-term investors.
- Pots have no workspace of their own (spec 0001, persona layer).

## Scope
- **Cadence** on every template:
  - pre-open;
  - event re-checks;
  - post-close only when not clean;
  - periodic (weekly / monthly / quarterly).
- **Pre-open check:** an 08:45 ET job publishes the pre-open ProfileCheck for intraday templates.
- **Event re-checks:** after a holdings or idea change on a trading template, the pot's check runs
  again and the change card carries the result (e.g. loss limit reached).
- **`get_pot_reviews`:** per pot, what is due by cadence (pre-open / daily / weekly / monthly /
  quarterly) and its channel id.
- **Pot channels:** a confined endpoint lets the alt-infra bridge principal record a pot's channel id.

## Risks and rollback
- Cadence fields default to today's behaviour.
- Removing the 08:45 job returns the pots to the 16:05 check only.
