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
catalyst-review@16:25` ET), one run at a time, each once per day. Every run publishes
`AdvisoryAnalysis` records whose claims cite server-minted evidence ids from the run's
evidence ledger. A run is **verified** only when it completed, the gateway confirms it,
and every claim is grounded.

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
hash of their normalized text (lower-cased, punctuation dropped, numbers replaced), so
"VIX closed at 27.4 …" and "VIX closed at 31.2 …" merge and the finding's `occurrences`
goes up. An agent that repeats itself does not inflate its own score.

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

- **runs** — scheduled vs on-demand, completion rate, verified rate, skips (budget);
- **tokens** — total, average per attempted run, and per *verified* run (the honest
  unit cost of a usable output);
- **findings** — by kind and status, reviewed count, **confirmed rate** =
  (confirmed + actioned) / reviewed, actioned count, median hours to review, repeats,
  and the backlog older than 7 days;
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

- `ALT_AGI_AGENT_DAILY_TOKEN_BUDGET` (400 000 per ET day) and
  `ALT_AGI_AGENT_MAX_TOKENS_PER_RUN` (150 000). A run starts only while a full per-run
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
| `AltAgiAgentScheduledRunFailed` | today's scheduled run finished without a verified completion |
| `AltAgiAgentGatewayDown` | `GET {AGENT_URL}/v1/models` failing for 15 min (critical) |
| `AltAgiAgentBudgetExhausted` | one more run no longer fits today's budget |
| `AltAgiAgentFindingsUnreviewed` | the oldest open finding is older than 7 days |

None of these affect trading. They make sure the tier keeps running and that someone
keeps grading it — without reviews, value can never be demonstrated.
