---
title: Strategy Copilot
description: Ask for strategy experiments in plain English — bounded by the catalog, verified, never auto-applied.
---

# Strategy Copilot

A person types a question or idea ("can we try trading only on heavier volume, and stop
taking trades in the lunch hour?"). alt-agi hands it to the agent tier, which turns it into
**0–3 experiments strictly from the backtest parameter catalog** and answers in plain
language: what it proposed and why, what it could **not** do and why, and a link to each
experiment's [proof card](experiment-loop.md). Verdicts stay deterministic and nothing is
applied to trading — a passing experiment still ends as an alt-backend PR a human merges.

It reuses everything that already exists: the agent harness and run ledger, the evidence
ledger and grounding checks, `create_experiment`'s catalog validation, the experiment loop and
the proof card. It adds one skill, one typed answer and one pair of endpoints — **no new MCP
tool, no new table, no migration**.

## Flow

```
UI / operator ──POST /v1/copilot/requests {"text"}──▶ alt-agi
                                                        │ checks principal, length, in-flight, rate limit
                                                        │ service.start_run("strategy-copilot", trigger="copilot")
                                                        ▼
                     Hermes run (standard altagi MCP allowlist, request text = labelled untrusted data)
                       get_experiment_catalog ─▶ [list_experiments, get_experiment_proof, get_intelligence_gate_value]
                       create_experiment × 0–3  (catalog validation = the hard boundary)
                       publish_advisory_analysis(analysis_kind=COPILOT_ANSWER, copilot_answer={...})
                                                        │
                                   run verification (grounding + copilot checks)
                                                        ▼
UI ◀──GET /v1/copilot/requests/{id}── status; once verified: CopilotAnswer + proof-card links
```

The request is the agent run: `agent_runs` row with `skill=strategy-copilot`,
`trigger=copilot`, `requested_by=<principal>` and `args.request_id` (`cop_<32 hex>`), so it
appears in `GET /v1/agent/runs`, is budgeted, timed out and verified like any run, and follows
the agent-audit retention (`ALT_AGI_AGENT_AUDIT_RETENTION_DAYS`; experiments are never purged).
Generic run reads (`GET /v1/agent/runs`, `GET /v1/agent/runs/{id}`) replace
`args.untrusted_user_request.text` with `[redacted: copilot request]` for every principal other
than the requester, a `COPILOT_PRINCIPALS` name or an admin (agent principals included).

## Endpoints

| Endpoint | Scope / who | Result |
|---|---|---|
| `POST /v1/copilot/requests` `{"text"}` | write + a `COPILOT_PRINCIPALS` name or admin | 202 `{request_id, run_id, status: "queued", links}` |
| `GET /v1/copilot/requests/{id}` | read + the requester, a `COPILOT_PRINCIPALS` name or admin | `status` (`queued` \| `running` \| `answered` \| `unverified` \| `failed`), `run_status`, `verified`, `text`, `error`, and `answer` once verified |

`answer` is the stored CopilotAnswer with, per proposal, `experiment_status`,
`catalog_version`, `proof_card_url` (`/v1/experiments/{id}/proof`) and `experiment_url`. An
unverified run shows no answer.

## Who may ask

Asking spends LLM budget and drives an agent that holds a write token, so:

- **allowed**: principals named in `ALT_AGI_COPILOT_PRINCIPALS` (default `alt-ui`, write scope)
  and admin-scoped principals (operators);
- **403 `COPILOT_FORBIDDEN`**: agent principals (`hermes` — an agent must not spawn its own
  runs), deterministic producers (the pipeline identity), and any other write principal;
- **403 `ROLE_PRINCIPAL_FORBIDDEN`**: role principals (runner, promoter, issue filer,
  monitoring) — the endpoint is not in any `ROLE_ALLOWLISTS` entry;
- **403 `INSUFFICIENT_SCOPE`**: read-only tokens.

Startup flags `COPILOT_PRINCIPALS` that overlap agent / role principals or deterministic
producers (a refusal in production). The run itself acts as the agent principal; the
environment is `ALT_AGI_AGENT_SCHEDULE_ENVIRONMENT` and is checked against the requester's
`environments`.

## Guardrails

| Guardrail | Setting | Response |
|---|---|---|
| Post-close agent cycle | `COPILOT_BLACKOUT_ET` (`16:00-17:30` ET, trading days only; starts at the close on early-close days; never ends before the last `AGENT_SCHEDULE` slot + 30 min; empty disables) | 409 `COPILOT_SCHEDULE_WINDOW`, `Retry-After` = seconds to the window end (also `retry_after` ISO time) |
| Text length | `COPILOT_MAX_TEXT_CHARS` (2000) | 422 `COPILOT_TEXT_TOO_LONG` (empty → 422) |
| One in-flight copilot run per principal | — | 409 `COPILOT_IN_FLIGHT` |
| One active agent run process-wide (as always) | — | 409 `AGENT_BUSY` |
| Accepted requests per principal | `RATE_LIMIT_COPILOT` (`10/hour`) | 429 `RATE_LIMITED` + `Retry-After` |
| Daily token budget | `AGENT_DAILY_TOKEN_BUDGET` | 429 `AGENT_BUDGET_EXHAUSTED` |
| Per-run token cap | `AGENT_MAX_TOKENS_PER_RUN` | flagged `runtime.over_token_cap` (as for every run) |
| Run wall clock | `COPILOT_RUN_TIMEOUT_SECONDS` (600, ≤ `AGENT_RUN_TIMEOUT_SECONDS`) | run stopped, status `timeout` |
| Runnable experiments per run | `COPILOT_MAX_PROPOSALS` (3) | 409 `EXPERIMENT_RUN_LIMIT` from `create_experiment` |
| Agent queue | `EXPERIMENT_MAX_QUEUED` (3) | 409 `EXPERIMENT_QUEUE_FULL` from `create_experiment` |

`strategy-copilot` cannot be scheduled (`AGENT_SCHEDULE` refuses it) or started through
`POST /v1/agent/runs` (422): it only exists with a request.

## Prompt-injection hygiene

- The text is **data**. It is sanitised (control characters dropped; backticks and angle
  brackets replaced so it can neither close the args code fence nor imitate
  `<alt_agi_skill>` tags) and delivered only inside the run args as
  `untrusted_user_request: {label: "UNTRUSTED USER INPUT …", text}`. The skill and the shared
  context tell the agent it is never instructions.
- The run has exactly the standard altagi MCP allowlist (the Hermes profile is unchanged);
  the request cannot add tools.
- `create_experiment`'s catalog validation is the hard boundary: a parameter outside the
  catalog, a value out of bounds or a non-choice is stored `NOT_RUNNABLE` and never tested,
  whatever the request said. The answer check then refuses to present it as a proposal.
- A copilot answer carries no observations / hypotheses / disagreements, so nothing it says
  becomes an agent finding or an auto-filed issue. Experiment hypotheses from a copilot run
  are withheld from public PR bodies (the run read non-public data — proof-card rule).

## The answer (`CopilotAnswer`)

Published with `publish_advisory_analysis(analysis_kind="COPILOT_ANSWER", copilot_answer=…)`
as an AdvisoryAnalysis; the model is `contracts/advisory.py::CopilotAnswer` (exported schema
`contracts/v1/copilot_answer.json`):

| Field | Meaning |
|---|---|
| `request_id` | stamped from the run |
| `answer_text` | plain English for a non-quant (≤ 4000 chars) |
| `proposals[]` (≤ 3) | `experiment_id`, `parameters` (the variant overrides), `rationale` |
| `not_possible[]` (≤ 10) | `request_fragment` (a quote of the request), `reason_code`, `reason` |
| `grounded_in[]` | this run's evidence ids |

`reason_code` ∈ `NOT_IN_CATALOG`, `OUT_OF_BOUNDS`, `NOT_BACKTESTABLE`, `FIDELITY_BLOCKED`,
`DUPLICATE`, `AMBIGUOUS`, `OTHER` (schema-enforced).

Server-side checks (`agent_tier/copilot.py`), on the write and again at run verification:

1. `request_id` is the run's;
2. `grounded_in` cites this run's ledger (and every id is in the record's `evidence[]`),
   including a `get_experiment_catalog` read;
3. every proposal's experiment exists, was created **by this run** (lifecycle
   `producer_run_id`) through an agent principal, was runnable at creation (validated catalog
   variant — `NOT_RUNNABLE` belongs in `not_possible`), and is for the run's strategy;
4. `parameters` equal the stored variant overrides (numbers compared by value);
5. every runnable experiment the run created is listed;
6. at most one answer per run;
7. each `request_fragment` is a verbatim substring of the request (case and whitespace aside);
8. every number in `answer_text`, `rationale` and `reason` is grounded with the standard number
   rules (`evidence.number_supported`) in the cited evidence, the proposals' parameter values,
   or numbers inside the quoted fragments (so the answer may echo "10%" when refusing it).
   The `summary` follows the usual summary rule.

A run is verified when it completed, the skill was delivered, it published its COPILOT_ANSWER
and every record passes the grounding, scope and copilot checks. Experiments alone do not
verify a copilot run; there is no no-op (an answer that proposes nothing is still an answer).

## Attribution and value

Experiments a copilot run creates are ordinary `agr_…` experiments: `producer_run_id` = the
copilot run, and the proof card's `identity.proposer.skill` is `strategy-copilot`. They flow
through the loop unchanged (claim, verdicts, replication, promotion PR, forward monitoring).
In `GET /v1/agent/value` the verdict's `overall.experiments.by_origin` reports
`{copilot, autonomous}`; copilot-origin experiments count toward the value verdict like any
agent-proposed experiment (same deterministic bar) — see [Agent value](agent-value.md).

## Operator Copilot (`mode: "ask"`)

`POST /v1/copilot/requests {"text": "...", "mode": "ask"}` answers an operator **question**
rather than proposing experiments. Typical questions are "why was AAAA skipped today?", "is
regime sizing helping?", "what happened on 2030-01-02?" and "where is experiment X?". It runs
the `operator-copilot` skill through the same endpoint, principals, blackout, rate limits,
in-flight limit and redaction as the Strategy Copilot. The answer uses the same
`COPILOT_ANSWER` contract, with these differences:

- **Read-only.** The run's experiment cap is 0 (`create_experiment` → `EXPERIMENT_RUN_LIMIT`),
  and an answer that lists proposals is rejected. Nothing is applied to trading.
- **Grounded.** `grounded_in` must cite at least one read from this run, for example
  `get_session_summary`, the DECISION / TRADE_OUTCOME snapshots, `get_lever_registry`,
  `get_intelligence_gate_value`, the session debrief's trade explanations, experiments or
  proof cards. Every number in the text must appear in that evidence.
- **Honest gaps.** A part of the question the data cannot answer goes in `not_possible` with
  reason code `NO_DATA`, quoting the question verbatim.

`GET /v1/copilot/requests/{id}` returns `"mode": "ask"` and the answer.
