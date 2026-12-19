---
title: Agent value measurement
description: How alt-agi proves (or fails to prove) that its mandatory, advisory agent tier adds value.
---

# Agent value measurement

The agent tier is **mandatory** — it runs in every deployment — and **advisory**: it
never touches the order path, deterministic records remain the decision of record, and
agent output never affects sizing. Running an LLM agent every trading day costs tokens,
so alt-agi measures whether that work pays off instead of assuming it does.

## What the agent produces

After the close on NYSE trading days the agent runs a fixed schedule
(`ALT_AGI_AGENT_SCHEDULE`, default `session-debrief@16:15, regime-review@16:20,
catalyst-review@16:25, pipeline-audit@16:30, strategy-optimization@16:40` ET), one run at a time, each once per day. Every run publishes
`AdvisoryAnalysis` records whose claims cite server-minted evidence ids from the run's
evidence ledger. The session-debrief waits (until the import's close + 45 min cutoff, early-close aware) for the post-close
import of EXECUTIONS / PERFORMANCE from alt-backend (due at close + 10 min, gated on the
backend reporting `SESSION_COMPLETE`) and is told in `args.inputs` whether its inputs
arrived, so "no trades" and "inputs missing" are reported differently.

### What "verified" means — exactly

A run is **verified** when all of these hold (`agent_tier/verification.py::_verify`):

1. the gateway's event stream (or, after a dropped stream, the status poll) ended
   `completed` and `GET /v1/runs/{id}` confirms `completed`;
2. the reviewed skill text was delivered with the run in the `/v1/runs` `instructions` (sha256 in `runtime.skill_sha256`);
3. the run published at least one record of the kind its skill is expected to produce
   (`agent_tier/skill_outputs.py`: session-debrief → SESSION_DEBRIEF, regime-review →
   REGIME_REVIEW, catalyst-review → CATALYST_REVIEW, performance-evaluation →
   PERFORMANCE_ANALYSIS, execution-analysis → ExecutionAnalysis / EXECUTION_ANALYSIS,
   portfolio-analysis → PORTFOLIO_ANALYSIS, quantitative-research → RESEARCH,
   strategy-optimization → STRATEGY_PROPOSAL, pipeline-audit → PIPELINE_AUDIT) — `outcome=published` — or it ended with
   a justified `report_no_op` (the skill's list read for the run's date returned zero
   rows, re-checked from the ledger) and published nothing — `outcome=no_op`;
4. every record it produced passes the grounding checks again: each claim cites this
   run's evidence ids, `evidence[]` equals the ledger rendering, every number in the
   summary / claim statements appears in the cited evidence, ExecutionAnalysis numbers
   equal the cited `get_execution_analytics` output, and skill, session date, strategy
   and environment equal the run's (they are stamped by alt-agi, never chosen by the
   agent).

Verified means *attributable, grounded and of the expected kind*. It does **not** mean
the analysis is right — that is what the human review below measures. Not checked
for numbers: dates, clock times, identifiers, index names, the unit constants
0/1/2/100/252/365/10000, hypothesis `test_plan`, `open_questions` and `limitations`.

## From claims to findings

Every time an agent principal publishes an `AdvisoryAnalysis` (including the
`SESSION_DEBRIEF`), alt-agi extracts three kinds of claims into `agent_findings`:

| Kind | Source field | Why it matters |
|---|---|---|
| `disagreement` | `disagreements[]` | The agent thinks a deterministic output is wrong or unexplained |
| `hypothesis` | `hypotheses[]` | A testable idea (often with an experiment) |
| `open_question` | `open_questions[]` | Something the data could not settle |

| `defect` | `defects[]` of a `PIPELINE_AUDIT` | A concrete error in a deterministic record: severity, record ids, check, expected vs observed |

(`observation_flag` is reserved and not extracted automatically.)

### The nightly pipeline audit (`pipeline-audit`, 16:30 ET)

`skills/pipeline-audit` audits the session's deterministic records — MarketRegimeAssessment
(premarket and the `-open` refresh, via `list_intelligence(include_superseded=true)`),
PremktScanResult, CatalystAssessment, CandidateRanking, EventCalendar, EligibilityAssessment —
for dates and reference bars, signs and arithmetic, text vs numbers, timing claims, stale
inputs and missing limitations, against independently fetched public data
(`get_market_data`, `calc`). It publishes one `AdvisoryAnalysis` of kind `PIPELINE_AUDIT`
with:

- `checks[]` — every check performed: `pass` / `defect` (must cite evidence, including this
  run's `get_intelligence` read of every record it judges) or `not_checked` (data gap, with
  the reason). An audit must contain at least one performed check, so a **clean audit (zero
  defects) proves what it looked at**;
- `defects[]` — `statement`, `severity` (`blocker` | `high` | `medium` | `low`),
  `record_ids`, `check`, `expected`, `observed`, `fix_area`, `grounded_in`. Every number in
  statement / expected / observed must appear in the evidence the defect cites (422
  otherwise), and the defect's records must have been read in full in the run.

`report_no_op` is accepted only when all six deterministic skills' list reads for the
date returned zero rows. Two real defects motivated this skill: an opening gap with the
wrong sign (today's partial bar used as the previous close) and a catalyst filing window
counted in calendar days while the text said trading days.

The same claim restated on another day is **one** finding: statements are compared by a
hash of their normalized text (lower-cased, punctuation and whitespace dropped, ISO dates
replaced) per (kind, strategy, skill), so "VIX closed at 27.4 on 2026-12-15." and "vix
closed at 27.4 on 2026-12-16" merge and the finding's `occurrences` goes up. Numbers are
kept: "VIX closed at 31.2 …" is a different claim. An agent that repeats itself does not
inflate its own score.

## Human review

Findings start `open`. An operator (admin token — every review lands in the admin audit
log) grades each one:

```bash
curl -s -H "Authorization: Bearer $READ_TOKEN" \
  "$ALT_AGI/v1/agent/findings?status=open&window_days=30"

curl -s -X POST -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  "$ALT_AGI/v1/agent/findings/fnd_.../review" \
  -d '{"verdict": "actioned", "note": "VIX>25 override now named in the record", "actioned_ref": "bb69a7d"}'
```

| Verdict | Meaning |
|---|---|
| `confirmed` | The finding is correct / useful |
| `actioned` | It led to a change — `actioned_ref` (commit, PR, experiment id) is required |
| `rejected` | Wrong, noise, or not useful |
| `duplicate` | Already known / already captured elsewhere |

The agent's own principal can never review its findings.

## Automatic escalation — no human in the loop

Owner decision: everything runs autonomously. A finding is **eligible** for a GitHub issue
when it is a `defect` with a severity in `ALT_AGI_AGENT_AUTO_ESCALATE_SEVERITIES` (default
`blocker,high`; empty disables), from a **verified** run (so every number passed the
server-side grounding checks at write time and again at verification), in an environment
listed in `ALT_AGI_AGENT_AUTO_ESCALATE_ENVIRONMENTS` (default `public` — the tracker may be
a public repo), with no issue filed yet. Findings are unique per dedupe key, so a defect the
audit restates on later days is the same finding (its `occurrences` grows) and is never
filed twice.

alt-agi holds **no GitHub token**. The host-side issue filer `alt_agi/ops/issue_filer.py` (stdlib +
the host's authenticated `gh` CLI) does the filing with a write-scoped `issue-filer`
principal (`ALT_AGI_ISSUE_FILER_PRINCIPALS`; admin also allowed, agent principals never):

1. `GET /v1/agent/findings/escalations` → title, body and labels rendered server-side:
   evidence table from the evidence ledger (tool, source, reference, data/known times,
   payload sha256), run id + verification, affected record ids with their GET paths; the
   agent's statement / expected / observed are quoted and labelled, @-mentions neutralised.
   The body starts with a hidden marker `<!-- alt-agi-finding: fnd_… -->`.
2. For each item the script searches the repo for an issue whose body carries the marker
   (idempotent across crashes) and otherwise runs `gh issue create` with labels
   `agent-finding` + `severity:<s>`, then `POST /v1/agent/findings/{id}/issue-filed
   {issue_url, issue_number}` (idempotent: a repeat returns `created: false`; a different
   issue → 409). The finding becomes `escalated`.
3. For every `escalated` finding it reads the state of the issue at the **stored**
   `issue_url` (owner/repo/number parsed from it — never `--repo` + a bare number; a URL
   that does not parse, whose number differs from the stored `issue_number`, or whose repo
   is not `--repo` is skipped) and posts
   `POST /v1/agent/findings/{id}/issue-state {state, state_reason, issue_url}` (a url other
   than the recorded one → 409).

**Hard escalation caps.** Severity is the agent's choice and a reworded defect is a new
finding, so a grounded-but-wrong audit could otherwise file issues in bulk. The server
applies two caps in `GET /v1/agent/findings/escalations`, whatever `limit` the filer asks
for: at most `ALT_AGI_AGENT_MAX_ESCALATIONS_PER_DAY` (default 3; 0 = none) per ET calendar
day, counting issues already recorded today, taken blocker-first then oldest; and at most
one per (record_id, normalized check) per ET day. The response reports `max_per_day`,
`filed_today`, `remaining_today`, `held_by_daily_cap` and `held_by_record_cap`; held
findings stay eligible for later days. The script files only the returned items and never
more than `remaining_today`.

Every agent-supplied string rendered into the title or body (statement, check, expected,
observed, fix area, record and evidence ids) is neutralised: `@` gets a zero-width space
(no pings) and `<!--` is escaped, so agent text can never spoof or hide the finding marker.
A failing item (gh or alt-agi error) is logged and skipped; the script keeps going and exits
non-zero at the end if any item failed.

Both callbacks are written to the admin audit log (actor = the filer principal). Run the
script from cron / a systemd timer on the host, e.g. every 30 minutes from 16:45 ET:

```bash
ALT_AGI_URL=http://localhost:8090 ALT_AGI_ISSUE_FILER_TOKEN=... \
  python -m alt_agi export-issue-filer /tmp/filer   # from the pinned image (alt-infra does this)
  python3 /tmp/filer/file_agent_issues.py --repo rrbanda/alt-agi   # --dry-run to preview
```

### Automatic confirmation

| Issue closed as | Finding status | Counts as |
|---|---|---|
| completed | `confirmed` | value (a confirmed defect) |
| not planned / duplicate | `rejected` | not value |
| reopened | back to `escalated` | pending |

Only defects are ever confirmed automatically. Disagreements, hypotheses and open
questions are opinions: the verdict reports them as **informational**, never as value.
Re-checking that a later audit no longer reproduces a defect after a code change was
considered and not implemented: "no longer reported" is indistinguishable from "not
checked again" or from the agent phrasing it differently, so it cannot be scored
rigorously.

## The value report

`GET /v1/agent/value?window_days=30` (read scope) summarises the window:

- **runs** — scheduled vs on-demand, completion rate, verified rate, skips (missed slots / invalid scope),
  `verified_published` vs `verified_no_op` (a justified "nothing to review" counts as
  verified but separately, and never raises the failed-run alert);
- **tokens** — total, average per attempted run, and per *verified* run (the honest
  unit cost of a usable output);
- **findings** — headline numbers count only grounded disagreements and hypotheses
  from **verified** runs: by kind and status, reviewed count, **confirmed rate** =
  (confirmed + actioned) / (reviewed − duplicate) (a duplicate verdict says nothing
  about merit), actioned count, median hours to review, repeats, and the backlog older
  than 7 days. `findings.excluded` reports what is left out: findings from unverified
  runs and open questions (which cite no evidence);
- **environment** — a token with an `environments` list sees only runs, findings and
  experiments of those environments (plus public findings), on `/v1/agent/value`,
  `/v1/agent/runs` and `/v1/agent/findings` alike (`ENVIRONMENT_FORBIDDEN` otherwise);
- **experiments** proposed by agent runs and whether results exist / met acceptance;
- **assessment** — one plain sentence:

| Situation | Assessment starts with |
|---|---|
| No attempted runs | "No agent runs … not being exercised" |
| Fewer than 10 reviewed findings | "N reviewed finding(s) (<10) … value not yet demonstrated" |
| ≥ 30 % confirmed/actioned and ≥ 1 actioned | "Value demonstrated" |
| < 10 % confirmed/actioned | "Low value" — revise skills or reduce the schedule |
| otherwise | "Mixed" |

A low verified-run rate (< 80 %) is appended as a caveat. The wording is deliberately
conservative: the report never claims value it has not been shown.

## The autonomous verdict

`GET /v1/agent/value` also returns `verdict` (`agent_tier/value.py::value_verdict`), built
only on automatic signals — no human reviews needed:

- **Window**: from `ALT_AGI_AGENT_VALUE_START_DATE` or, when empty, the ET date of the first
  verified scheduled run, to now; `trading_days` = NYSE trading days in the window. The derived
  start is persisted in the `metadata` row `agent_value_start_date` (one row per environment
  filter) the first time it is found, so purging old agent runs cannot move it. It can only be
  reset by deleting that row (offline) or by setting `ALT_AGI_AGENT_VALUE_START_DATE` (always wins).
- **Per skill and overall**: runs, attempted, verified, verified no-op, failed, tokens,
  verified rate; findings of verified runs by kind, defects by severity, defects open /
  escalated / confirmed / rejected — **confirmed / rejected come only from the auto-filed
  issue's closure** (completed / not planned or duplicate); an admin review verdict never
  counts and is reported separately as `admin_reviewed` — informational (non-defect) count,
  findings excluded as from unverified runs; experiments proposed by status and
  `experiments_evaluated` / `experiments_improved` from
  `alt_agi.storage.experiments_eval.experiment_outcome_counts(db)` (verdicts in
  `experiment_lifecycle`, agent-proposed `agr_…` experiments only; +1 per forward-confirmed and
  −1 per reverted promotion — see [Experiment loop](experiment-loop.md));
  `experiments.by_origin` splits the proposals into `copilot` (created by a
  [Strategy Copilot](strategy-copilot.md) run — a human asked) and `autonomous` (every other
  skill). Copilot-origin experiments **count** toward the verdict like any other `agr_…`
  experiment: the agent designed the variant and the verdict is the same deterministic one;
  `by_origin` lets a reader discount them; never
  inferred from proposal status, a spec field or an agent-reported `acceptance_met`; `tokens_per_confirmed_defect` (cost proxy);
  `median_hours_to_settle` (defect created → issue closure synced).
- **Verdict**:

| Verdict | When |
|---|---|
| `COLLECTING` | no verified scheduled run yet, or fewer than `ALT_AGI_AGENT_VALUE_MIN_DAYS` (28) trading days |
| `VALUE_SHOWN` | confirmed defects + improved experiments ≥ `ALT_AGI_AGENT_VALUE_MIN_CONFIRMED` (3) **and** verified-run rate ≥ 0.8 |
| `NO_VALUE_YET` | otherwise — `recommendation`: "consider ALT_AGI_AGENT_REQUIRED=false" (an owner decision; alt-agi never changes configuration) |

Gauges: `altagi_agent_value_verdict{verdict}`, `altagi_agent_confirmed_defects`,
`altagi_agent_escalations_pending`, `altagi_agent_escalations_oldest_pending_age_seconds`.
Alerts: `AltAgiAgentEscalationsNotFiled` (eligible defects unfiled > 24 h — the host filer
is not running), `AltAgiAgentNoValueYet` (info, verdict NO_VALUE_YET for a day).

The older `assessment` sentence (below) is still reported; it depends on human reviews and
is informational in an autonomous deployment.

### Not part of this verdict: the intelligence-gate value check

Whether the deterministic intelligence gate improves P&L is measured separately by
`GET /v1/analytics/intelligence-gate` (see [Analytics](../reference/api/analytics.md)). It is an
automatic, deterministic signal, but it grades the deterministic CandidateRanking the worker gates on,
not the agent tier, so it is deliberately not counted in `value_verdict`. Surfacing it next to the agent
verdict is a follow-up.

## Cost controls

- No token budget (owner decision: cost is not a concern). Token usage Hermes reports is
  recorded per run (`runtime.tokens`), totalled in `/v1/agent/value` and
  `altagi_agent_tokens_total`, and shown in `GET /v1/agent/status` (`budget.used_tokens`;
  the former limit fields there are constant: `unlimited: true`). The retired
  `ALT_AGI_AGENT_DAILY_TOKEN_BUDGET` / `ALT_AGI_AGENT_MAX_TOKENS_PER_RUN` env vars are
  ignored (startup logs a note).
- Wall clock bounds every run: `AGENT_RUN_TIMEOUT_SECONDS` (alt-agi stops the run) and the
  Hermes profile's `agent.run_budget_seconds` (870 s; the agent is told to wrap up at 80 %).
- MCP read tools return compact JSON summaries by default; full records are one
  `get_*` / `include_full` call away. Reference: a live regime-review run took 47 s and
  ~72k tokens (an earlier untrimmed run 278k).

## Alerts

`deploy/alerts/alt-agi.rules.yml`, group `alt-agi-agent-tier`:

| Alert | Fires when |
|---|---|
| `AltAgiAgentScheduledRunMissing` | a scheduled entry has no run 30 min after its slot on a trading day |
| `AltAgiAgentScheduledRunFailed` | today's scheduled run finished without a verified completion (a verified no-op is a success; an attempt awaiting its bounded retry is not failed yet) |
| `AltAgiAgentGatewayDown` | `GET {AGENT_URL}/v1/models` failing for 15 min (critical) |
| `AltAgiAgentFindingsUnreviewed` | the oldest open finding is older than 7 days |
| `AltAgiAgentEscalationsNotFiled` | an eligible defect has had no issue recorded for 24 h (host filer down) |
| `AltAgiAgentNoValueYet` | the autonomous verdict has been `NO_VALUE_YET` for a day (info) |

None of these affect trading. They make sure the tier keeps running and that someone
keeps grading it — without reviews, value can never be demonstrated.
