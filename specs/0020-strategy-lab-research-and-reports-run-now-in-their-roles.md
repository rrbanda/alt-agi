---
id: "0020"
title: "Strategy Lab: research and reports run now, in their roles (supersedes 0019)"
status: approved
areas:
  - alt_agi/ops/lab_bridge.py
  - alt_agi/ops/hermes_cron.py
  - alt_agi/services/lab.py
  - alt_agi/services/lab_trials.py
  - alt_agi/agent_tier/**
  - alt_agi/main.py
  - agent-profiles/hermes/altagi/cron-jobs.yaml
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
  - tests/integration/test_lab_events.py::test_saving_or_refining_an_idea_runs_research_now_in_the_analyst_profile
  - tests/integration/test_lab_events.py::test_research_a_spec_a_build_or_a_trial_result_runs_the_report_now
  - tests/integration/test_lab_events.py::test_run_now_is_deduplicated_capped_and_never_blocks_the_write
  - tests/unit/test_hermes_cron.py::test_lab_jobs_label_each_run_by_its_minute
  - tests/contract/test_skills.py::test_quant_states_the_real_schedule_and_state_never_a_guess
non_goals:
  - webhook routes or event-only jobs for the lab (see Problem)
  - changing what research or a report contains (spec 0017)
  - removing the scheduled slots (they stay as the safety net)
  - in-thread replies (issue #160)
---

# 0020 — Strategy Lab: research and reports run now, in their roles

**Supersedes 0019.** Same goal: no idea waits for a slot. The mechanism changes because 0019's can't
work here:
- Hermes webhook routes, and the event-only jobs they fire, live only in the default profile. That
  profile runs on the account token and posts as `pm-alerts`.
- Lab research must run on the public principal (spec 0017, enforced in `begin_run`), and reports
  must post as @quant.

## Problem and evidence
The first live idea (`idea_64ab5bc7636e5930`, 2026-12-23 23:28 ET) waited for the 10:00 slot.
@quant invented a reason ("the office runs light on holidays"). Firing the role-profile jobs by
hand through Hermes' jobs API worked at once: research `agr_f1a8…` and the report `agr_9b1f…` were
both verified and published. The fixed slots of 0017 make feedback lag by up to a day.

## Scope
- **Run now.** alt-agi asks Hermes to run the existing role-profile job immediately
  (`POST /p/<profile>/api/jobs/<id>/run`, `ALT_AGI_AGENT_URL` + `ALT_AGI_AGENT_API_KEY`, the same API
  `hermes-cron-sync` uses). The job is looked up by name in its role's profile.
  - Research: `altagi-strategy-research-am` in `analyst`, when an idea is saved or refined.
  - Report: `altagi-strategy-report-am` in `quant`, when research lands, a spec is approved, a build
    is registered or a trial step finishes.
- **One run per firing.** The lab job prompts label each run by its minute
  (`subject="<job>-<HH:MM ET>"`), so a run-now never collides with that day's scheduled run, which
  still dedupes per minute.
- **Safety:** at most one run-now per idea and state, and a daily cap. Fire-and-forget: a failure is
  logged and counted, and never blocks or fails the write. The fixed slots stay.
- **@quant tells the truth about timing.** Asked about progress, it reads `get_lab_idea` and states
  the state and the real next step (research starts within minutes of saving, else the next
  scheduled slot). It never offers a reason that is not in the record.

## Done when
- Saving or refining an idea runs research now in the analyst profile.
- Research, a spec, a build or a trial result runs the report now.
- Run-now is deduplicated and capped, and never blocks the write.
- Lab jobs label each run by its minute.
- The quant skill states the real schedule and state, never a guess.

## Risks and rollback
- **Run storms.** One run-now per idea and state, plus a daily cap; runs share the main slot, so a busy
  slot refuses and the next slot catches up.
- **Rollback:** switch run-now off (code path guarded by `AGENT_URL`); the slots keep working.
- **alt-infra:** none (alt-agi already holds the agent URL and key).
