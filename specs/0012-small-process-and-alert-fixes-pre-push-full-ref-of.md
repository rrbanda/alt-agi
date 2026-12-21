---
id: "0012"
title: "Small process and alert fixes: pre-push full ref, office-job alert link"
status: approved
areas:
  - .githooks/pre-push
  - .github/workflows/build.yml
  - deploy/alerts/alt-agi.rules.yml
contracts:
  - process
  - deploy
done_when:
  - tests/unit/test_scope_gate.py::test_pre_push_judges_against_the_full_origin_main_ref
  - tests/unit/test_scope_gate.py::test_ci_judges_against_the_full_remote_ref
  - tests/contract/test_alert_rules.py::test_scheduled_run_alerts_say_how_to_find_an_office_jobs_runs
non_goals:
  - any change to scripts/scope_gate.py, the alert expressions, `for`, labels or severities
  - new metrics, labels or endpoints
  - the `--range origin/main` usage example in scripts/scope_gate.py's docstring and spec 0010's text (both
    still valid; only the hook and CI change)
---

# 0012 — Small process and alert fixes

## Problem and evidence
- **#132:** `.githooks/pre-push` runs `scope_gate.py --range origin/main`. Git resolves `origin/main` as a
  tag, then a local branch, before `refs/remotes/origin/main`, so a local branch or tag named `origin/main`
  makes the hook judge against the wrong base. Reproduced by the pre-approval review: with a local branch
  `origin/main` at an older commit, a docs-only branch is refused for main's code. Spec 0010 already uses
  the full ref for merges.
- **CI has the same weakness, narrower:** `.github/workflows/build.yml` sets `BASE: origin/${{
  github.base_ref }}`, used both to pick the gate (`git show "$BASE:scripts/scope_gate.py"`) and for
  `--range`. With `fetch-depth: 0`, a repository tag named `origin/main` would shadow the remote-tracking
  ref there (branches can't, since checkout maps them to `refs/remotes/origin/*`).
- **#129:** since spec 0009, the scheduled-run missing / failed gauges use an office job's Hermes **job
  name** (e.g. `altagi-chief-wrap`) as the `skill` label, so brief and wrap never mask each other. The
  alerts' descriptions point to `GET /v1/agent/runs?skill={{ $labels.skill }}`, which returns nothing for a
  job name. Also, `AltAgiAgentScheduledRunMissing` points only to `GET /v1/agent/status`, whose `schedule`
  lists alt-agi's own `AGENT_SCHEDULE` slots, not Hermes-cron jobs.

## Scope
- `.githooks/pre-push`: fetch as today, then run `scope_gate.py --range refs/remotes/origin/main`.
- `.github/workflows/build.yml`: `BASE: refs/remotes/origin/${{ github.base_ref }}` (same uses; nothing
  else in the workflow changes).
- `deploy/alerts/alt-agi.rules.yml`: both scheduled-run alerts' `description` annotations add: "An office
  job's label is its Hermes job name (e.g. `altagi-chief-wrap`). Its runs are found with `GET
  /v1/agent/runs?skill=<the job's skill>&session_date=<today>`: the run whose `args.subject` is the job's
  subject in the chief schedule of `agent-profiles/hermes/roles.yaml` (e.g. `altagi-chief-wrap` → skill
  `chief-brief`, subject `wrap`)." The Missing alert's description also gets that runs lookup for any
  Hermes-cron job. Text only: `expr`, `for`, labels and severity are unchanged.
- `docs/reference/metrics-and-alerts.md` ("Scheduled agent runs"): one sentence on finding an office
  job's runs (skill from `cron-jobs.yaml`, subject from `roles.yaml`), and a CHANGELOG entry.

## Done when
- `test_pre_push_judges_against_the_full_origin_main_ref`: a temporary repo (the `_repo` helper plus a copy
  of `scripts/scope_gate.py`, no remote) with code on main; `refs/remotes/origin/main` = main's tip; a local
  branch named `origin/main` at the commit before the code; a `docs/x` branch off main that changes only
  `docs/a.md`. Running this repo's real `.githooks/pre-push` (`sh <ROOT>/.githooks/pre-push`, cwd = the
  temporary repo, stdin empty) exits 0 with "scope gate: ok". The old `--range origin/main` refuses the same
  setup for main's code file, and a local tag named `origin/main` does not change the result.
- `test_ci_judges_against_the_full_remote_ref`: the scope-gate job's `BASE` in `.github/workflows/build.yml`
  is `refs/remotes/origin/${{ github.base_ref }}`, and every `--range` and `git show "$BASE:…"` in that job
  uses `$BASE`.
- `test_scheduled_run_alerts_say_how_to_find_an_office_jobs_runs`: both alerts' `description` contains `job
  name`, `args.subject`, `GET /v1/agent/runs?skill=`, `session_date=` and `roles.yaml`; the Missing alert
  keeps its `GET /v1/agent/status` pointer. `expr`, `for` and `labels` stay
  `altagi_agent_scheduled_run_missing == 1` / `5m` / `{severity: warning, team: domain}` and
  `altagi_agent_scheduled_run_failed == 1` / `1m` / `{severity: warning, team: domain}`.

## Risks and rollback
- The CI change touches the required `scope-gate` check. The ref exists in every pull-request run
  (`actions/checkout` with `fetch-depth: 0` creates `refs/remotes/origin/<base>`), and the change's own PR
  exercises it. Alert text ships with the next image pin (`export-alert-rules`). Revert = this spec's
  commit.
