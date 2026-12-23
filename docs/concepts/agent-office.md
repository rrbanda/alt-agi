# The agent office: roles, profiles and jobs by role

Spec 0002 (tasks R1–R4 of spec 0001). alt-agi's Hermes agents work as an office of roles. Each role
is one Hermes profile and one Mattermost bot, with its own persona, tools, principal and channel.

## The workspace contract

This page is the single description of the Mattermost workspace for agents: the **what**.
alt-infra (`rrbanda/alt-infra`) implements the **how**: the server, the bots, channel creation,
tokens in the vault, sidebar and notifications. Its documents point here instead of repeating this.
The design of record is spec 0001 (owner-approved).

| Channel | Kind | Owner and bot | alt-agi principal | Chat | State |
|---|---|---|---|---|---|
| `#decisions` | notifying | `@chief` (bot `chief`); cards from alt-infra's bridge and actuator | `chief` (read; its own office run slot, spec 0009); chat `chief-chat` | read: answers from records, no run, no write (spec 0011, `chief-desk`); allowed users = owner | live (I1, 2026-12-22); chief jobs with role mode |
| `#trading` | channel | `@pm` (bot `pm`, role profile `pm`); `@pm-alerts` (bot `pm-alerts`, the default profile, delivery-only: event-only jobs such as alert-investigation, answers nobody) | `hermes`; chat `hermes-chat` | `@pm`: actions, writes approved in the thread (approvers = owner); no mention needed in #trading (free-response channel, spec 0014); `@pm-alerts`: none | live (I1, 2026-12-22) |
| `#research` | channel | `@analyst` (bot `analyst`) | `hermes-public` (public data only) | none, post only (allowed users unset) | live (I1); jobs with role mode |
| `#pot-<label>` | private, one per pot | `@coach` (bot `coach`) | `hermes`; chat `hermes-chat` | actions plus journal | I3 live (office-sync creates the channel and records it, spec 0008); pot reviews post to `#trading` until role mode |
| `#product` | channel | `@product` (bot `product`) | `hermes`; chat `product-chat` | read: signals and proposals from records, records nothing (spec 0011); no mention needed in #product (spec 0014) | live (I1); jobs with role mode |
| `#ops`, `#ops-critical` | channel / notifying | `@sre` (HolmesGPT) | `holmesgpt` (confined; spec 0003; /mcp per spec 0009) | HolmesGPT's own | live (REST facts; MCP after alt-infra's live compatibility test) |
| `#engineering` | channel | `@engineer` (Pi) status, mirrored by alt-infra | none | none | live: incident handoffs; PR mirror planned (I5) |
| `#deploys` | feed | alt-infra's release reconciler | none | none | live |
| `#desk` | feed | alt-backend desk events (deterministic) | none | none | channel live (I1); feed with alt-backend K2 |
| DM | direct | `@coach` (bot `coach`; `CHANNEL_COACH` = the coach↔owner DM), `@chief` | as above | as above | live (I1) |

Rules every channel follows (spec 0001, the workspace contract):

- **One owner agent** per channel, with a declared schedule and triggers (`roles.yaml`). Its output
  arrives, or `@chief` reports it missed (spec 0003 deliverables).
- **Results only.** Anything that needs the owner becomes a card in `#decisions`.
- **Approvals are the owner's, in Mattermost**, verified by account id:
  - chat writes: Hermes' approval prompt in the thread (`approvals.approvers: ${MATTERMOST_APPROVERS}`,
    `approvers_only`);
  - cards in `#decisions` (alt-infra's actuator): ✅ approves (spec approvals, restarts, ALT-ORB-01
    pause), ⏪ approves a rollback, kill and resume each need their own reaction, ❌ denies.
- **Bots never act on other bots' posts.** Agents hand work to each other through records and MCP.
- **Notifications:** only `#decisions` and `#ops-critical` notify; everything else is muted. The
  sidebar groups Needs me / Desk / My money / Ops.
- **One owner per install.** A second person runs their own install with their own workspace
  (`docs/guides/own-install.md`), never a channel in yours.

### Who builds what

| Piece | Repo | Where |
|---|---|---|
| Roles, profiles, tools, jobs, deadlines, per-pot jobs | alt-agi | spec 0002 (this page) |
| Pot cadence, pre-open check, pot `channel_id` (`PUT /v1/profiles/{id}/channel`, bridge only) | alt-agi | spec 0004 |
| Briefing, deliverables, scorecards, `chief` / `holmesgpt` principals | alt-agi | spec 0003 |
| Office run slot for `@chief`, subjects, `nothing_to_report`; chief / HolmesGPT on `/mcp` | alt-agi | spec 0009 |
| Office skills (`chief-brief`, `staff-review`, `product-discovery`, `pot-preopen`) | alt-agi | spec 0007 |
| Read-only chat for `@chief` / `@product`: chat readers `chief-chat` / `product-chat`, `chat: read`, the `chief-desk` chat skill | alt-agi | spec 0011 |
| Chat-reader tokens (`ALT_AGI_CHIEF_CHAT_TOKEN`, `ALT_AGI_PRODUCT_CHAT_TOKEN`), `chief-chat` in `ALT_AGI_OWNER_PRINCIPALS`, the two bots' `MATTERMOST_ALLOWED_USERS` | alt-infra | I1 rollout of spec 0011 |
| Bots per role, `#research` / `#product` / `#desk`, sidebar, tokens, `CHANNEL_*` ids | alt-infra | I1 |
| Deterministic brief fallback | alt-infra | I2 |
| Pots → private channels (create, then record the id) | alt-infra | I3 |
| ALT-ORB-01 pause / resume / kill cards (after alt-backend K1) | alt-infra | I4 |
| `#engineering` PR mirror | alt-infra | I5 |
| HolmesGPT's alt-agi principal over MCP | alt-infra | I6 |

## The role registry

`agent-profiles/hermes/roles.yaml` lists the roles. `alt_agi/agent_tier/roles.py` loads and validates it.

| Role | Channel | Principal | Owns |
|---|---|---|---|
| `chief` | #decisions | `chief`: its own class — a read-only principal (spec 0003) whose office skills run in alt-agi's office run slot, bound to it (spec 0009; production `/mcp` admits it); chat: `chief-chat` (spec 0011) | the front door; chief-brief (brief + wrap), staff-review (spec 0007); in chat it follows `chief-desk` |
| `pm` | #trading | `hermes` (chat: `hermes-chat`) | session-debrief, pipeline-audit, strategy-optimization, weekly-review, alert-investigation, the on-demand strategy skills and the strategy / operator copilots |
| `analyst` | #research | `hermes-public` | premarket-check, regime-review, catalyst-review |
| `coach` | one channel per pot, DMs | `hermes` (chat: `hermes-chat`) | profile-review, profile-feedback, profile-copilot, chat-action, pot-preopen; one job per pot (+ a pre-open job per pre-open pot) |
| `product` | #product | `hermes` (chat: `product-chat`) | product-discovery (spec 0007) |

The loader enforces these rules:

- Every alt-agi skill (`AGENT_SKILLS`) and every cron job in `cron-jobs.yaml` belongs to exactly
  one role.
- Every tool is a real MCP tool.
- Pot changes and journal entries (`CHAT_ONLY_TOOLS`) exist only on a role's chat servers.
- A read-only role (`chief`) carries only `begin_run`, `end_run`, `report_no_op`,
  `publish_advisory_analysis` and scheduled jobs (its office runs, spec 0009) — never another write
  tool, chat writes or `report_capability_gap`.
- A `subject` sits on chief schedule entries only (`{job, deadline, subject}`), required there and
  unique within the role: the subject the job's office run passes to `begin_run`, so one office
  skill can run (and be owed) twice a session.
- Chat never goes through the cron principal: the cron read server on Mattermost would record chat
  reads in an active cron run's evidence ledger and break that run's grounding. Two chat modes:
  - `chat: actions` (`pm`, `coach`): the chat-slot principal `hermes-chat` (`office.chat_principals`),
    writes behind Hermes' approval prompt, journal entries trusted;
  - `chat: read` (`chief`, `product`; spec 0011): the role's own **chat reader**
    (`office.chat_reader_principals`, mirror of `ALT_AGI_CHAT_READER_PRINCIPALS`: `chief-chat`,
    `product-chat`) — a read token that never holds or resolves to a run. Its reads enter no evidence
    ledger, every write is refused (`READ_ONLY_PRINCIPAL`), and chat answers are not records (not
    grounded or verified). `chat_servers` holds `principal`, `token_env` and an optional `read` list
    (extra read tools for chat only; never a run, write, chat-only or capability-gap tool); `approve` /
    `journal` are refused.
- One chat reader per `read` role: no two roles share a chat principal or chat `token_env`, and a chat
  `token_env` is never any role's cron `token_env` (else chief's chat reads would enter its office
  run). An `actions` principal is never a chat reader, and a chat reader is never a cron or chat-slot
  principal.
- A role whose cron principal is public-only (`office.public_principals`, mirror of
  `ALT_AGI_AGENT_PUBLIC_PRINCIPALS`) never chats: `analyst` stays `chat: none`.
- `chat_skills` (`read` roles only) are skills the role follows in conversation — never an alt-agi
  run: each owned by one role, never one of any role's `skills` / `also_uses` / pot-job skills, never
  in `AGENT_SKILLS` (so `begin_run`, `start_run`, `POST /v1/agent/runs`, `AGENT_SCHEDULE` and
  copilot refuse them). `chief` follows `chief-desk`.
- `@chief`'s chat reads the owner's pots (`get_my_pots`, `get_person_overview`, `get_pot_reviews`)
  when `chief-chat` is in `ALT_AGI_OWNER_PRINCIPALS`, in its token's one account environment;
  `product-chat` reads no person data.
- A role's workspace is a `${CHANNEL_<ROLE>}` placeholder, and no two roles share one.
- Each scheduled job has a deadline (HH:MM ET). Spec 0003 measures deliverables against it.

`pm` keeps `pipeline-audit`: the audit reads the paper-environment ranking, which the public-only
analyst token cannot see.

## One profile per role

`alt-agi export-hermes-config DEST` still writes the single-profile files (`DEST/config.yaml`,
`DEST/profiles/altagi-public/`, `DEST/skills/`) unchanged. It now also writes, for each role:

- `DEST/roles/<role>/config.yaml`: the default profile's hardening (model, disabled toolsets, memory,
  terminal backend, tool search off) with the role's own parts:
  - `mcp_servers` exposing only the role's tools, under the role's token;
  - explicit `platform_toolsets`. `api_server: []`, because only the default profile runs the API
    server and the webhook. `mattermost` follows the role's `chat` mode: `none` = `[]`, `actions` =
    the chat principal's servers, with writes behind Hermes' approval prompt; `read` =
    `[altagi_chat, memory, skills, session_search]`, where `altagi_chat` is the role's read tools plus
    `chat_servers.read` under the chat reader's token (`trust: full`, no run or write tool, no
    `approvals` block, no `MATTERMOST_APPROVERS`); a `read` role's SOUL.md says how it answers in chat
    and names its chat skills;
  - the role's `mattermost:` settings, with placeholders.
- `DEST/roles/<role>/SOUL.md`: the persona. It covers who the agent is, where it posts, what it
  owns (skills, jobs, deadlines), its limits and hand-offs, and the rest of the office.

The deploy mounts each role directory at `/opt/data/profiles/<role>/`. It provides the tokens, the
`CHANNEL_*` ids and the bot credentials. `contracts/deploy-contract.json` → `hermes_roles` lists,
per role, the principal, the profile's env and its jobs. Every profile `hermes-cron-sync` reaches (the
default, `altagi-public` and each role) also gets `API_SERVER_KEY`, its own Hermes API key, set to the
value of `ALT_AGI_AGENT_API_KEY`: the sync authenticates to all of them with that one key, and a
different value means 401 and no write (spec 0013). The analyst profile is delivery-only: its
memory must stay public, so nobody chats with it (`MATTERMOST_ALLOWED_USERS` stays unset).

## Jobs by role (`hermes-cron-sync --roles`)

Without `--roles`, the sync behaves exactly as before (single profile). With `--roles`:

- Every job in `cron-jobs.yaml` runs in its role's profile and delivers to
  `mattermost:<CHANNEL_<ROLE>>`. Event-only jobs (alert-investigation) stay in the default profile,
  which alone holds the webhook route, and still deliver to their role's channel.
- The sync resolves placeholders from its own environment. An unset or malformed one fails the sync
  before any write.
- @coach's single `altagi-pot-reviews` job is replaced, per advisory pot, by a job
  `altagi-pot-<slug>-<hash>` and its retry job `…-retry`. The hash of the exact strategy_id keeps
  names collision-proof: ids differing only in case or `._:`, or a slug like `reviews`, never clash.
- The sync reads the pots from `GET /v1/profiles/reviews` with `ALT_AGI_CRON_SYNC_TOKEN`. That
  token **must be a read-scoped principal with no `environments` restriction**: alt-agi silently
  leaves out the pots a restricted token cannot read. The sync fails if alt-agi cannot be read or
  the body is malformed (no `pots` list, or missing `due` / `session_date`): pots are never
  assumed empty.
- Each pot job:
  - delivers to the pot's own channel (`channel_id`, recorded by the deploy, spec 0004);
  - asks `get_pot_reviews` what is due for that pot (review, monthly feedback, heartbeat,
    re-confirmation) and replies `[SILENT]` when nothing is;
  - is staggered from 18:05 ET by `stagger_minutes`, because alt-agi keeps one active run.
- The retry job fires again `retry_after_minutes` later (1, 2 and 3 h). alt-agi refuses a second
  run `busy` while one is active (900 s timeout; a feedback day runs a review and a feedback), so a
  pot that was refused is redone that evening. A finished review leaves `due`, a finished feedback
  is refused `duplicate`, and the retry stays `[SILENT]`. Capacity is about four runs an hour: raise
  the retries if many pots are due on a feedback day.
- A pot with no recorded channel, an invalid strategy_id or an invalid channel id is reported as
  `skip` (with the reason) and keeps any job it already has. One bad pot never fails the sync. The
  pot's free-text label never enters a job prompt.
- While any pot has no job of its own, the single-profile `altagi-pot-reviews` job is **kept**
  (reported as `keep`). That happens when no `channel_id` is recorded yet (spec 0004 adds it to
  `GET /v1/profiles/reviews`) or the pot was skipped. The kept job:
  - stays in the default profile and posts to the account home channel, as before;
  - covers **only** the pots without a job, named by strategy_id in its prompt, never by label;
  - fires at @coach's slot, with the same retry job (`altagi-pot-reviews-retry`, +1/+2/+3 h,
    midnight-capped);
  - takes the first stagger slot. The per-pot jobs then start one slot later and never fire in the
    same minute. Switching to role mode early therefore never stops a pot's review or monthly
    feedback.

  Once every pot has its job, `--prune` disables both kept jobs, and the per-pot jobs start at
  @coach's slot.
- Fires never cross midnight ET: they would land on the next weekday's session, and Friday's would
  never run. Retries that would are dropped, and a pot whose own slot would is skipped (`no slot
  before midnight ET`).
- The sync reads every profile's live jobs and plans everything before the first write. If any
  profile cannot be read (not mounted: 404, restarting, 5xx), the sync fails with no write. Writes
  then go creates and updates first, disables last, so the role profiles' jobs exist before the
  default profile's copies stop.
- `--prune` only **disables**: the jobs of a deleted pot, and the single-profile copies the role
  profiles took over (in the default and `altagi-public` profiles). A sync that saw too few pots is
  undone by the next good one, which resumes the jobs.

To switch, the deploy runs `hermes-cron-sync --roles --apply --prune`, once the role profiles are
mounted and the channels exist. To roll back, it runs the plain sync again, which resumes the
disabled single-profile jobs, and unmounts the role profiles, which takes their jobs with them.

## The office skills and their jobs (spec 0007)

| Job | Role, slot | Fires (ET) | Deadline | Skill → output | Silent when |
|---|---|---|---|---|---|
| `altagi-chief-brief` | @chief, office slot | 08:30 weekdays, `subject="brief"` | 08:50 | chief-brief → `OFFICE_BRIEF` | the whole-office briefing is quiet (`nothing_to_report`) |
| `altagi-staff-review` | @chief, office slot | 12:00 weekdays, `subject="monthly"` | 12:30, month's first session only | staff-review → `STAFF_REVIEW` | never: `begin_run` refuses it `not due` on other sessions |
| `altagi-chief-wrap` | @chief, office slot | 17:45 weekdays, `subject="wrap"` | 18:05 | chief-brief → `OFFICE_BRIEF` | the whole-office briefing is quiet |
| `altagi-product-discovery` | @product, main slot | Mondays 12:00, retries 13:00 and 14:00 | 15:00 | product-discovery → ≤ 3 `PRODUCT_PROPOSAL` | no signal record is uncited (`no_new_signals`) |
| `altagi-preopen-<slug>-<hash>` (+ `-retry`) | @coach, main slot | 09:05 weekdays, 3 min apart per pot, retries +5 / +10 min | 09:28 | pot-preopen → `PROFILE_REVIEW` | the session's pre-open (or event) check is clean (`clean_pre_open`) |

- **Chief jobs run in role mode only.** Their prompts in `cron-jobs.yaml` call
  `begin_run(skill=..., subject=...)` with the subject roles.yaml declares; any refusal (`not due`,
  `duplicate`, `busy`) is a `[SILENT]` reply. `hermes-cron-sync` without `--roles` leaves them out: the
  default profile's `hermes` token cannot begin an office skill.
- **Evidence checks** (422 on write, re-checked at verification): an `OFFICE_BRIEF` cites at least one
  `get_briefing` read of its run for the run's session and no other read, and is held to the
  no-personal-advice check; a `STAFF_REVIEW` cites a `get_role_scorecards` read of its run; a
  `PRODUCT_PROPOSAL` (`publish_advisory_analysis(product_proposal=...)`) cites in `grounded_in` a
  `get_product_signals` read of its run, its `signal_record_ids` and success measure (signal, group key)
  come from that read, its numbers are checked like every agent write, and a fourth proposal citing the
  same run is refused. The proposals ledger keeps its own sync-time grounding.
- **product-discovery's no-op** needs this run's `get_product_signals(include_full=true, window_days ≥
  30)` read and its `list_product_proposals` read (both payloads kept) with no signal record id that no
  proposal cites; a compact or shorter-window read does not count. A holiday Monday skips the week and
  owes nothing.
- **pot-preopen** begins with `begin_run(skill="pot-preopen", subject=<pot>)` and is refused until the
  pot's pre-open (or event re-check) check for the session is stored. A harness run without `end_run`
  times out after 240 s (every other skill keeps `AGENT_RUN_TIMEOUT_SECONDS`), so one hung pot cannot
  hold the main slot past the others. Its no-op reads the stored record the `get_profile` read showed:
  deterministic, `producer_run_id` `profile-check-pre-open-<date>` or `profile-check-event-<date>`
  (never the post-close check, never another session's), clean.
- **Pre-open jobs** (`roles.yaml` `pot_jobs.pre_open`): `hermes-cron-sync --roles` generates one job and
  one retry per pot with a recorded `channel_id` whose template `cadence.pre_open` is true — never
  `due_by_cadence`, which is false on a weekend sync. Retry fires share the hour (`M1,M2 H`); fires at or
  after 09:28 are dropped; a pot whose first fire would be at or after 09:28 is skipped and reported, and
  `--prune` keeps its existing pre-open jobs. About seven pots fit the window.
- **Deliverables** (`GET /v1/briefing`, scorecards): chief-brief is two deliverables (brief, wrap) by
  subject; staff-review is owed only on the month's first session (roles.yaml `first_session: true`);
  each pre-open pot with a channel, existing when its slot fires, owes one `pot-preopen` per trading day
  by 09:28 (a justified no-op counts). Many pre-open pots plus a slow premarket-check can miss 09:28:
  reported missed, never silent.
