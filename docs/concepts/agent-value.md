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
catalyst-review@16:25, strategy-optimization@16:40` ET), one run at a time, each once per day. Every run publishes
`AdvisoryAnalysis` records whose claims cite server-minted evidence ids from the run's
evidence ledger. The session-debrief waits (≤ 20 min after its slot) for the post-close
import of EXECUTIONS / PERFORMANCE from alt-backend (due at close + 10 min, gated on the
backend reporting `SESSION_COMPLETE`) and is told in `args.inputs` whether its inputs
arrived, so "no trades" and "inputs missing" are reported differently.

### What "verified" means — exactly

A run is **verified** when all of these hold (`agent_tier/service.py::_verify`):

1. the gateway's event stream (or, after a dropped stream, the status poll) ended
   `completed` and `GET /v1/runs/{id}` confirms `completed`;
2. the reviewed skill text was delivered inline (sha256 in `runtime.skill_sha256`);
3. the run published at least one record of the kind its skill is expected to produce
   (`agent_tier/skill_outputs.py`: session-debrief → SESSION_DEBRIEF, regime-review →
   REGIME_REVIEW, catalyst-review → CATALYST_REVIEW, performance-evaluation →
   PERFORMANCE_ANALYSIS, execution-analysis → ExecutionAnalysis / EXECUTION_ANALYSIS,
   portfolio-analysis → PORTFOLIO_ANALYSIS, quantitative-research → RESEARCH,
   strategy-optimization → STRATEGY_PROPOSAL) — `outcome=published` — or it ended with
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

(`observation_flag` is reserved and not extracted automatically.)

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

## The value report

`GET /v1/agent/value?window_days=30` (read scope) summarises the window:

- **runs** — scheduled vs on-demand, completion rate, verified rate, skips (budget),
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

## Cost controls

- `ALT_AGI_AGENT_DAILY_TOKEN_BUDGET` and `ALT_AGI_AGENT_MAX_TOKENS_PER_RUN` (default 0 =
  unlimited; owner decision: quality over cost). A run starts only while a full per-run
  cap still fits in what is left of today's budget; on-demand requests get HTTP 429 and
  scheduled entries are recorded as `skipped` with the reason.
- Runs over the per-run cap are flagged `runtime.over_token_cap` (their verification is
  not changed — a costly run can still be correct).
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
| `AltAgiAgentBudgetExhausted` | one more run no longer fits today's budget |
| `AltAgiAgentFindingsUnreviewed` | the oldest open finding is older than 7 days |

None of these affect trading. They make sure the tier keeps running and that someone
keeps grading it — without reviews, value can never be demonstrated.
