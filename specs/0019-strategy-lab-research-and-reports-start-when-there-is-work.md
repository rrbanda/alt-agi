---
id: "0019"
title: "Strategy Lab: research and reports start when there is work"
status: approved
areas:
  - alt_agi/ops/lab_bridge.py
  - alt_agi/ops/agent_bridge.py
  - alt_agi/services/lab.py
  - alt_agi/services/lab_trials.py
  - alt_agi/ops/hermes_cron.py
  - alt_agi/agent_tier/**
  - alt_agi/main.py
  - agent-profiles/hermes/**
  - skills/strategy-intake/**
  - skills/strategy-research/**
  - skills/strategy-report/**
  - contracts/deploy-contract.json
  - scripts/gen_deploy_contract.py
contracts:
  - hermes
  - skills
  - contracts
done_when:
  - tests/integration/test_lab_events.py::test_saving_or_refining_an_idea_fires_research_for_that_idea
  - tests/integration/test_lab_events.py::test_research_or_a_trial_result_fires_the_report
  - tests/integration/test_lab_events.py::test_events_are_signed_deduplicated_and_never_block_the_write
  - tests/unit/test_hermes_cron.py::test_lab_event_jobs_are_event_only_and_owned_by_their_roles
  - tests/contract/test_skills.py::test_quant_states_the_real_schedule_and_state_never_a_guess
non_goals:
  - changing what research or a report contains (spec 0017)
  - removing the scheduled slots (they stay as the safety net)
  - in-thread replies (issue #160)
---

# 0019 — Strategy Lab: research and reports start when there is work

## Problem and evidence
The first live idea (`idea_64ab5bc7636e5930`, 2026-12-23 23:28 ET) waited for the next fixed
research slot (10:00 ET the next day). The owner asked "are you stuck?". @quant answered with an
invented reason ("the office runs light on holidays"). Research and the report then had to be
fired by hand. Spec 0017 runs the lab skills only at fixed slots (10:00 / 13:00 / 19:00 ET on
weekdays), so feedback can lag by up to a day.

## Scope
- **Events, the same pattern as alert investigation.** alt-agi posts a signed webhook to Hermes
  (`AGENT_WEBHOOK_URL`, `AGENT_WEBHOOK_SECRET`).
  - A Hermes route fires the event-only jobs `altagi-strategy-research-event` (@analyst, public
    profile) and `altagi-strategy-report-event` (@quant). The trigger context carries the idea id
    as the run's `subject`, so each event is one run.
  - Research fires when an idea is saved or refined. The report fires when research lands, a spec
    is approved, a build is registered or a trial step finishes.
- **Safety:** at most one event per idea and state, and a daily cap. A failed post never blocks or
  fails the write (fire-and-forget, logged and counted).
- The fixed slots stay, as the safety net for a lost event.
- **@quant tells the truth about timing.** Asked about progress, it reads `get_lab_idea` and states
  the state and the real next step: "research starts within minutes of saving", or the next
  scheduled slot if an event was lost. It never offers a reason that is not in the record.

## Done when
- Saving or refining an idea fires research for that idea.
- Research, or a trial result, fires the report.
- Events are signed and deduplicated, and never block the write.
- The lab event jobs are event-only and owned by their roles.
- The quant skill states the real schedule and state, never a guess.

## Risks and rollback
- **Event storms.** One event per idea and state, plus a daily cap.
- **Rollback:** remove the two event jobs and the route. The slots keep working.
- **alt-infra:** none expected (the webhook URL and secret already exist). If the role profiles need
  the route, it ships with the alt-agi image's Hermes config like the alert route.
