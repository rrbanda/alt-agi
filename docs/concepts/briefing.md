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
- Pre-open per-pot jobs (@coach, spec 0007): every pot with a recorded channel and a pre-open
  cadence, existing when its slot fires, owes one `pot-preopen` per trading day by the absolute
  `pot_jobs.pre_open.deadline` (09:28 ET); a justified no-op (a clean pre-open check) counts.
- A roles.yaml entry with `first_session: true` (@chief's `altagi-staff-review`) is owed only on the
  month's first trading day; @chief's `altagi-chief-brief` and `altagi-chief-wrap` run the same skill
  and are two deliverables, matched by subject.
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
the headline numbers. The default profile's read servers (`altagi`, `altagi_chat`) and @chief's
role profile carry both tools (spec 0009).

## Read principals

- **`chief`** (`ALT_AGI_CHIEF_PRINCIPALS`): its own class, read-only across alt-agi. Every GET
  route and the pure analytics POSTs; anything else → 403 `READ_ONLY_PRINCIPAL` whatever its
  token's scopes — except `POST /v1/intelligence` inside its own office run (below). Its token holds
  exactly `["read"]` and an `environments` list with exactly one account environment (`paper` or
  `live`, optionally plus `public`). It is **not** an agent principal: its reads never enter (or
  bind) a main or chat run's evidence ledger — only its own office run's. Production refuses a
  `chief` that is also an agent, role, copilot or worker principal or a producer, that holds more
  than read, or whose token has no / two account environments.
- **`holmesgpt`** (`ALT_AGI_HOLMESGPT_PRINCIPALS`): a confined, read-only role principal for
  alt-infra's HolmesGPT (@sre). Allowed: `GET /v1/session/today`, `/v1/ops/freshness`,
  `/v1/ops/alerts`, `/v1/pipeline/status`, `/v1/agent/status` and `GET /v1/briefing` as `role=sre`
  (no decisions; any other role → 403). Everything else → 403 `ROLE_PRINCIPAL_FORBIDDEN`.
- The run reader (`altinfra-bridge`) also reads `GET /v1/briefing`.

**MCP (spec 0009).** Production `/mcp` (`mcp_server/asgi.py`) admits agent principals, `chief`
and `holmesgpt`.

- **HolmesGPT** may call only `get_ops_status` and `get_briefing` (as `role=sre`): a server-side
  per-principal allow-list (`mcp_server/core.py`) refuses every other tool, `calc` included, before
  it runs. It never begins a run.
- **@chief** begins its office skills (the chief role's `skills` in roles.yaml, spec 0007) with
  `begin_run`, in alt-agi's **office run slot**, beside the main and chat slots. The run is bound
  to the chief principal that began it (`requested_by`): only that principal's reads, `calc` refs
  and writes resolve to it; another chief's reads are not recorded and its writes are refused. An
  office run never blocks, and is never blocked by, a main or chat run.
  - `begin_run` needs a trading day and a `subject` declared by a chief schedule entry
    (`{job, deadline, subject}`) whose cron job runs the skill; a second verified run of the same
    skill, subject and session is a `duplicate`. The run keeps the default strategy (no ALT-ORB-01
    profile check) and takes the chief token's one account environment. Only a chief principal may
    begin an office skill (never `start_run`, `POST /v1/agent/runs` or `AGENT_SCHEDULE`), and a
    chief principal begins nothing else.
  - Inside its run, chief's only write is its skill's AdvisoryAnalysis kind through
    `POST /v1/intelligence` (`producer_run_id` = that run; provenance rules 1–7, grounding, run
    scope and number checks as for agents; no findings, no escalation) or a justified
    `report_no_op`. `report_capability_gap` is refused for chief; every other write stays 403.
  - The no-op rule `nothing_to_report`: the run's own `get_briefing` read of the whole office
    (`role` omitted or `chief`) for its session, payload kept, with no decision, every
    deliverable `on_time`, `late` or `pending` (fail closed: `missed`, `late_in_progress`,
    `not_visible` — a job in an environment chief's token cannot read — or anything else is not
    quiet), `info.sre.alerts_firing == 0` and the kill switch allowing trading. That is what a
    `[SILENT]` reply records.
  - Office runs time out like harness runs, are swept at startup, show as `office_run` in
    `/v1/agent/status` and count in `/v1/agent/value` and the chief scorecard.
- **Everyone else fails closed:** holmesgpt, the run reader, role principals and any other
  non-agent principal resolve to no run — write tools, `report_no_op`, `end_run`,
  `report_capability_gap` and `calc` refs are refused and their reads are not recorded. Calls
  without a principal (in-process, e.g. `/v1/agent/status`) and the anonymous test principal keep
  the main slot.

A chief job's deliverable is matched per job by (skill, subject, session): one office skill run
twice a session (a brief and a wrap) is two deliverables; the row's own `subject` stays null.
Office jobs are visible in the office run's environment (the chief token's account environment),
not `AGENT_SCHEDULE_ENVIRONMENT`.

## Rollback

Read-only additions. Removing a principal from its setting (or not issuing its token) turns it off.
Removing the chief / holmesgpt names from `/mcp` admission turns the office slot's MCP path off.
