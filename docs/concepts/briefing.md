# Briefing and accountability

The agent office (spec 0001) runs alt-agi's work through AI staff. Spec 0003 makes that work
visible and measurable without asking: one briefing of what the owner must decide and what every
role delivered, and a monthly scorecard per role. Both are deterministic reads of alt-agi's own
records — no LLM, no writes. alt-infra's bridge renders the brief, the wrap and the decision cards
from them (I2); `chief-brief` and `staff-review` (spec 0007) narrate them.

## `GET /v1/briefing?session_date&role`

Read scope. `session_date` defaults to today (US/Eastern). `role` is one of `chief`, `pm`,
`analyst`, `coach`, `product`, `sre`; omitted or `chief` returns the whole office.

| Field | What |
|---|---|
| `decisions[]` | What the owner must decide, each with a stable `decision_id`, the owning `role`, `kind`, `what`, `why`, a `deadline` (ISO-8601 UTC), the `safe_default` and `links`. Sorted by deadline. |
| `deliverables[]` | The session's scheduled jobs, each `on_time`, `late`, `late_in_progress`, `missed`, `pending` or `not_visible` (below). |
| `deliverables_summary` | Counts by status and the on-time rate over the judged ones. |
| `info` | Per role, the facts it works from. |

Decisions are the **current** state: an open PR stays a decision until it is merged or closed.
Deliverables and pot checks belong to the asked-for session.

### Decisions

Every decision's safe default is to **do nothing**; `safe_default.effect` says what that leaves in
place.

| Kind | `decision_id` | Role | Deadline | Doing nothing |
|---|---|---|---|---|
| `pot_reconfirm` | `reconfirm:<pot>:<rules_confirmed_on or never>` | coach | the week's last trading day 18:05 ET (the heartbeat) | the rules stay as written; asked again next week |
| `pot_drawdown` | `drawdown:<pot>:<session>` | coach | the next session's open (09:30 ET) | nothing is sold; the daily check keeps flagging it |
| `experiment_promotion` | `promotion-pr:<experiment>` | pm | the next trading day 07:30 ET (deploys are refused 07:30–16:15) | the PR stays open; parameters unchanged |
| `experiment_reversal` | `reversal-pr:<experiment>` | pm | the next trading day 07:30 ET | the promoted parameters stay; forward monitoring continues |
| `readiness` | `go-live-readiness:<strategy>` | pm | the week's last trading day 18:05 ET | the strategy stays on paper (live is never a runtime action) |
| `finding_issue` | `finding:<finding>` | chief | the next trading day 18:30 ET (the engineer's fix-pr run) | the escalated issue stays open; nothing is fixed |
| `chat_card` | `card:<run>` | pm / coach | the run's start + `AGENT_RUN_TIMEOUT_SECONDS` | the change is not made; the run times out |

Sources: `services.pot_reviews` (re-confirmation after 91 days) and the session's ProfileCheck
(`plan:drawdown` at attention); `GET /v1/experiments/promotions|reversals` (only `PR_OPENED` /
`REVERSAL_PR_OPENED` wait for the owner; `PROMOTABLE` / `REVERSAL_PROPOSED` wait for the promoter
and are info); the strategy tear sheet's readiness card (a decision only when every criterion is
met); escalated `defect` findings whose GitHub issue is open; and active `chat-action` runs (Hermes
holds a chat write until an approver answers; alt-agi cannot see the prompt itself, so an active
chat run is reported as "a card may be waiting"; it is @coach's when the run's `strategy_id` is a
pot, @pm's when it is the scheduled strategy). A decision never carries agent free text: the
finding decision names the severity, the skill and the issue number only. At most 10 finding
decisions are listed; `info.chief.findings` gives `finding_issues_open` (all of them) and
`finding_issues_not_listed` (the rest), so none is silently dropped.

### Deliverables

The schedule comes from the role registry (`agent-profiles/hermes/roles.yaml`, spec 0002): each
job's deadline (HH:MM ET) and, from `cron-jobs.yaml`, the skill its runs carry and the weekdays its
cron fires on.

- A job is expected on NYSE trading days whose weekday its cron fires on (the weekly review on
  Fridays). Deadlines are clock times: Hermes fires at fixed ET times, early closes included, so an
  early close does not move them.
- Its runs are the skill's attempts of that session with trigger `harness` (Hermes cron) or
  `schedule` (alt-agi's AGENT_SCHEDULE), the pair `begin_run` deduplicates on. On-demand, copilot,
  chat and evaluation runs never satisfy a deliverable.
- **One deliverable per job and session, whatever the retries.** Delivered = the first VERIFIED
  attempt (a justified no-op counts), judged by its finish time: `on_time` at or before the
  deadline, `late` after it. No verified attempt: `pending` before the deadline; after it
  `late_in_progress` while an attempt is still running, else `missed`; with `attempts`,
  `last_status` and `in_progress`.
- Per-pot jobs (@coach): a pot whose session check is not clean owes a `profile-review`; on the
  month's first session every pot created by then owes a `profile-feedback` (the pot's creation
  date, never the query window: a session read before its check is stored still owes it, as
  `pending`; a pot owes nothing for months before it existed). Their deadline is the upper bound of
  the pot's staggered slot: `pot_jobs.time + stagger_minutes × (position + 1) + deadline_minutes`.
  The single-profile `altagi-pot-reviews` job they replace is not counted separately.
- Event-only jobs (alert investigation) have no deadline and are not deliverables.
- A missed deliverable is listed, never dropped. Public-scope jobs (@analyst's premarket check,
  regime and catalyst reviews) are visible to every reader. A token that cannot read an account
  job's environment sees it as `not_visible`, without run data; pots it cannot read are not listed.
- `role=sre` (HolmesGPT) gets the office jobs only: no per-pot row and no run id.

### Info

- `chief`: escalated finding issues open (count and those not listed as decisions), unreviewed
  defect findings older than 7 days.
- `pm`: experiments promotable without a PR yet, reversals proposed, readiness gaps per strategy.
- `coach`: pots, the pots due for review, re-confirmations, drawdown hits, `feedback_due`.
- `sre`: the kill switch, positions at risk (the session's PORTFOLIO snapshot of the scheduled
  strategy: open positions, those losing; "no snapshot" is said, never "no positions"), firing
  ops alerts, escalations the issue filer has not filed for 24 h, and the missed (or late, still
  running) deliverables — for `role=sre` without per-pot ones.
- every role: `deliverables` (its counts).

## `GET /v1/agent/roles/scorecard?window_days=30`

Read scope, 1–92 days. Per role:

| Block | What |
|---|---|
| `deliverables` | on time / late / missed over the window's trading days, `on_time_rate`, `missed_ids` |
| `runs` | runs, attempted, verified, `verified_rate`, justified no-ops, failed (eval replays and chat actions excluded, as in `/v1/agent/value`) |
| `findings` | defects of its verified runs settled by **automatic** signals only: the auto-filed issue closed completed (`defects_confirmed`) or not planned / duplicate (`defects_rejected`); `admin_reviewed` is informational and never counts |
| `experiments` | experiments its runs proposed, by lifecycle status (the server's verdicts) |
| `approval_health` | its chat actions: written, declined or not written, unfinished, `written_rate` |
| `tokens` | the tokens of its runs and chat actions, per run and per verified run over the same runs (evaluation replays excluded everywhere) |

A run belongs to the role that owns its skill; a `chat-action` belongs to @pm when it is about the
scheduled strategy, else to @coach. A token with an `environments` list counts only runs in those
environments (and the experiments they proposed) and findings from them or public records.

## MCP read tools

`get_briefing(session_date, role, include_full)` and `get_role_scorecards(window_days, include_full)`
return the same data as the endpoints and are recorded in the caller's run evidence ledger like
every read, so `chief-brief` and `staff-review` can cite their numbers. Compact by default: the
briefing keeps only deliverables that are not on time (the summary counts all); the scorecards keep
the headline numbers. The default Hermes profiles get the tools with the skills that use them
(spec 0007).

## Read principals

- **`chief`** (`ALT_AGI_CHIEF_PRINCIPALS`): read-only across alt-agi. Every GET route and the pure
  analytics POSTs; anything else → 403 `READ_ONLY_PRINCIPAL` whatever its token's scopes. Its token
  holds exactly `["read"]`. It is **not** an agent principal: it starts no run, and its reads never
  enter (or bind) a run's evidence ledger — an agent principal reading during another principal's
  run would take that run's ledger. Production refuses a `chief` that is also an agent, role,
  copilot or worker principal or a producer, or that holds more than read.
- **`holmesgpt`** (`ALT_AGI_HOLMESGPT_PRINCIPALS`): a confined, read-only role principal for
  alt-infra's HolmesGPT (@sre). Allowed: `GET /v1/session/today`, `/v1/ops/freshness`,
  `/v1/ops/alerts`, `/v1/pipeline/status`, `/v1/agent/status` and `GET /v1/briefing` as `role=sre`
  (no decisions; any other role → 403). Everything else → 403 `ROLE_PRINCIPAL_FORBIDDEN`.
- The run reader (`altinfra-bridge`) also reads `GET /v1/briefing`.

**MCP.** `/mcp` admits agent principals only in production (`mcp_server/asgi.py`), so neither
`chief` nor `holmesgpt` can connect there: @chief has no `/mcp` in production until spec 0009 gives
it its own run slot and admission; both read the REST endpoints. Outside production they can
connect, and tools that call REST behind `/mcp` use the caller's token: read tools work within the
REST rules (HolmesGPT only its allowlist), publish / experiment tools get 403, and `begin_run` is
refused (not an agent principal). Not every write tool goes through REST: `report_no_op` records a
no-op in-process against the main slot's active run whoever calls, and is stopped only by its
evidence check (the cited ids must come from that run's ledger, which @chief never writes to). So
@chief's read-only guarantee over `/mcp` is "no REST write, no run of its own", not a per-tool
refusal; spec 0009 should close it with the run slot.

## Rollback

Read-only additions. Removing a principal from its setting (or not issuing its token) turns it off.
