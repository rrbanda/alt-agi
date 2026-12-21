---
id: "0001"
title: "The agent office — Altoguarda run from Mattermost by AI staff"
status: approved
owner: founder
repos: [alt-agi, alt-infra, alt-backend]
---

# 0001 — The agent office

## Problem and evidence

The owner runs Altoguarda (an autonomous paper→live strategy business plus personal pots for
12 advisory personas) alone. Today:
- Mattermost has bots that answer questions and post alerts, so the owner has to know which bot to ask.
- `#trading` mixes strategy research, personal money and chat.
- Approvals happen in two places.
- The briefings ignore alt-agi's product: pots, re-confirmations, drawdown plans, experiment PRs,
  the readiness card.
- Personas all get one 18:05 review, which is too late for day traders and too often for investors.
- Nothing proposes features; code-first work causes scope creep.

Research behind the design (2026-12-20):
- Solo founders are limited by knowing what to build, not by code.
- Heavy spec frameworks backfire (Böckeler / Thoughtworks).
- Coding works best as one writer plus an independent reviewer; agent swarms don't (Cognition 2026).
- Rules that must hold go in hooks or CI, not prompts (Anthropic).
- Don't automate a process before running it by hand.

## Success measures (checked live, phase L)

| Measure | Target |
|---|---|
| Notifying posts on a normal day | ≤ 2 posts + the decision cards |
| Scheduled deliverables on time (or a "missed" notice) | ≥ 95 %, 100 % accounted for |
| Each pot served on its persona's cadence | 100 % of pots |
| Agent loops in chat | 0 |
| Spend per agent visible on its monthly scorecard | from month 1 |
| Features built without an approved spec | 0 (gate) |

## Verified facts (sources on this machine, Hermes v1.0.5 = the production pin)

- **Multiplexing gateway:** one Hermes host runs several agents (profiles), each with its own bot
  tokens, sessions and memory (`user-guide/multi-profile-gateways.md`). Only the default profile may
  run the API server or webhook.
- **Cron delivery:** cron `deliver` accepts `mattermost:<channel_id>[:thread]`, comma lists
  (`cron/scheduler_delivery.py`). A `[SILENT]` final reply suppresses delivery.
- **`send_message`:** the tool exists (`gateway/outbound/send.py`) behind an outbound guard. Whether
  a cron run may call it is **unverified** (task V1).
- **Mattermost platform:** DMs are always answered, `MATTERMOST_FREE_RESPONSE_CHANNELS` exists,
  and thread reply mode is available.

## Target design

### Staff (one Hermes profile and bot each, unless noted)

| Agent | Job | Workspace | Data / powers |
|---|---|---|---|
| `@chief` | front door; brief and wrap; decision queue; missed deliverables; monthly staff review | `#decisions`, DM | read-only, everything |
| `@pm` | strategy business: debrief, readiness, the 200-trade review, the lab, trading risk | `#trading` | account read; experiments |
| `@analyst` | markets and data quality | `#research` | public data only |
| `@coach` | the owner's pots, one channel each | `#pot-<label>` channels, DM | chat principal; pot changes |
| `@product` | proposes features from evidence; backlog; outcome verdicts | `#product` | read-only signals; proposals only |
| `@sre` (HolmesGPT) | platform, incidents, releases | `#ops` | alt-infra; read-only trading facts over MCP |
| `@engineer` (Pi) | fix-tier PRs; mirrored | `#engineering` | GitHub allowlist |

Feeds (deterministic): `#desk` (session tape, risk line, halts), `#deploys`.
Notifying places: `#decisions`, `#ops-critical`. Sidebar: **Needs me** / **Desk** / **My money** / **Ops**.

### The workspace contract (every autonomous channel)

1. One owner agent with a declared schedule and event triggers (the role registry).
2. Its output arrives, or a "missed" notice does (`@chief`).
3. It posts results only. Anything that needs the owner becomes a card in `#decisions`.
4. Agents hand work to each other through records, MCP or one bounded request, mirrored into the
   thread. Bots never act on other bots' chat posts.
5. A kill switch and a monthly scorecard.

### The persona layer

- **Pots:**
  - each pot has its own private channel, with `@coach` as home agent;
  - creating a pot creates its channel (alt-infra reconciles pots into channels; the pot stores the channel id);
  - the autonomous strategy (ALT-ORB-01) stays with `@pm` / `#trading` / `#desk`.
- **Cadence by template:**

| Templates | Pre-open (08:45) | Events (a fill or idea recorded) | Post-close | Periodic |
|---|---|---|---|---|
| day_trader, futures_day_trader | pot brief (stand-down, blackout, earnings, loss limit) | loss limit / stand-down → card | review if not clean | monthly habits |
| swing_trader, event_trader, short_seller | earnings or filings inside the hold | invalidation crossed | review if not clean | weekly heartbeat, monthly |
| options_trader, premium_seller | earnings before expiry | uncovered call | review if not clean | monthly |
| fundamental_investor, income_investor | — | — | only on filing / dividend change | monthly feedback |
| asset_allocator, tactical_allocator, retirement_investor | — | — | only on band / trend breach | monthly contribution check, quarterly rebalance + re-confirmation |

- **Owner hats:** CEO → `@chief`, fund owner → `@pm`, personal investor or trader → `@coach`,
  operator → `@sre`, product owner → `@product`.

### Control from chat

- **Pause, resume and kill** for ALT-ORB-01 are decision cards. The owner's ✅ goes through alt-infra's
  gated executor, which runs alt-backend's control command inside the orb-worker container:
  `podman exec orb-worker-orb-worker python -m app.orb_control <pause|resume|kill|go-live|status> --actor <owner> --reason "<text>" [--card <card_id>]`.
  - It adds no network surface and no new secret; only the host's executor can run it.
  - Output: one JSON object (action, outcome, refusal, before, after, open_positions, event_id, note).
  - Exit codes: 0 applied, 3 refused, 2 bad input, 1 error.
  - Every request, applied or refused, is appended to `orb_control_events`.
  - `status` feeds the office card. After a kill, the running session keeps entries closed even if
    resumed; the next session starts clean.
  - pause = no new entries (stops and exits keep working);
  - kill = block entries and flatten;
  - resume is refused while a flatten is running or positions remain open.
- **Going live is not a runtime action, ever.** alt-backend's paper image refuses anything but paper.
  The only route to live is a different, signed image and a deploy.
  - The office carries a **go-live readiness card**: facts only, from alt-agi's readiness card against
    the owner's live criteria.
  - Any path to live needs the owner's explicit decision, outside this spec. alt-infra would then
    act through the live image and a deploy.
  - `go-live` is always refused with `GO_LIVE_DISABLED` (exit 3) and audited.
  - Off-host paging stays a precondition for any live decision.

### Engineering and discovery

- **Pipeline:** `@product` proposes (weekly, ≤ 3, from evidence) → card → spec-lite → the owner's
  signed approval → a coding agent builds it (Claude Code / Codex / OpenCode / Pi) inside the scope
  gate → an independent reviewer checks it against the spec → PR → merge → outcome verdict.
- **Gate:** git hooks plus a required CI check with no bypass; one script for every tool.

## Non-goals

- Agents never message other agents through chat.
- No LLM router.
- No new harnesses (Hermes, HolmesGPT and Pi only).
- No multi-person install.
- Agents never change trading logic (alt-backend).
- Agents never merge.
- No runtime switch to live trading (a live path, if ever, is a separate signed image + deploy on the owner's explicit decision).

## Tasks (the order of work)

Legend: **A** = alt-agi (this repo; `A*` lanes may run in parallel as separate agents in separate
worktrees), **I** = alt-infra session, **B** = alt-backend session, **O** = the owner.
*Hotspots* (one integrator edits them, serially): `alt_agi/mcp_server/server.py` (TOOL_NAMES),
`alt_agi/agent_tier/tool_failures.py`, `alt_agi/main.py` routers, `agent-profiles/hermes/altagi/config.yaml`,
`AGENTS.md`, `CHANGELOG.md`, goldens.

### Phase 0 — verify and stabilise (blocks the live phases, not the alt-agi build)
| ID | Owner | Task | Acceptance |
|---|---|---|---|
| V1 | A | Can a cron run call `send_message` to a Mattermost channel id (v1.0.5 guard semantics)? | written answer from the source; if no, D1 = per-pot cron jobs generated from pots |
| V2 | I | multiplexing gateway with one Mattermost bot per profile, on the live Hermes | 2 bots answering in their own channels |
| V3 | I + O | deploy current main (#77–#100) and check it live | schema 23, person endpoints, `[SILENT]`, card approvals seen live |

### Phase 1 — the process kit (alt-agi lane A1; everything after uses it)
| ID | Task | Touches | Acceptance |
|---|---|---|---|
| P1 | `specs/` template + README; this spec approved | `specs/**` | template fields are machine-checked |
| P2 | `scripts/scope_gate.py` (tiers by branch, declared areas and contracts, signed approval, done-when tests) + `.githooks/` + CI `scope-gate` job | `scripts/`, `.githooks/`, `.github/workflows/` | unit tests per rule; blocks out-of-scope edits |
| P3 | `/triage`, `/spec`, `/review-vs-spec` once in `engineering/commands/` + installer for Claude Code, Codex, OpenCode; Claude Code PreToolUse hook + `--no-verify` deny rule | `engineering/`, `.claude/settings.json`, `scripts/` | the same commands available in all three tools |
| P4 | `AGENTS.md` process section (integrator) | `AGENTS.md` | — |
| P5 | O: SSH signing key behind Touch ID added to `specs/allowed_signers` | — | `scripts/spec approve` verifies |

### Phase 2 — alt-agi foundation (lanes A2–A5 in parallel after P1–P2)
| ID | Lane | Task | Depends | Touches | Acceptance |
|---|---|---|---|---|---|
| R1 | A2 | role registry `agent-profiles/hermes/roles.yaml` (role → skills, MCP tools, schedule, workspace, deadlines, limits) + loader + validation | P2 | `agent-profiles/hermes/roles.yaml`, `alt_agi/agent_tier/roles.py`, tests | every skill and cron job belongs to exactly one role |
| R2 | A2 | `export-hermes-config` emits one profile per role (persona file, MCP include list, toolsets, Mattermost settings placeholders) | R1, V2 | `alt_agi/ops/hermes_cron.py`, `agent-profiles/hermes/<role>/` | golden of exported tree; least privilege test |
| R3 | A2 | cron jobs reassigned to role profiles; delivery to `${CHANNEL_*}` placeholders resolved by alt-infra | R1 | `agent-profiles/hermes/altagi/cron-jobs.yaml`, `hermes_cron.py` | sync plan test |
| R4 | A2 | role-aware skill context (who I am, where, limits, hand-offs) | R1 | `skills/_shared/**`, `skills/*` | skill contract tests |
| B1 | A3 | `GET /v1/briefing` (decisions[] with deadline and safe default, info[] per role) | P2 | `alt_agi/services/briefing.py`, `alt_agi/api/briefing.py` | integration test of a full day |
| B2 | A3 | deliverable deadlines + misses from roles.yaml × agent runs | R1 | `alt_agi/services/deliverables.py` | a missed slot appears in the briefing |
| B3 | A3 | role scorecards (on time, verified, findings confirmed, verdicts, approval health, spend) | B2 | `alt_agi/services/scorecards.py` | monthly window test |
| B4 | A3 | read principals: `chief` (read-only) + confined `holmesgpt` (ops facts) | P2 | `alt_agi/config/roles.py`, `alt_agi/api/auth.py` | confinement tests |
| C1 | A4 | template cadence (pre-open / events / post-close / periodic) | P2 | `alt_agi/contracts/profile.py` | every template declares one |
| C2 | A4 | 08:45 pre-open check job for intraday templates | C1 | `alt_agi/scheduler/jobs.py`, `alt_agi/services/profile_checks.py` | stand-down / blackout / loss limit in the pre-open check |
| C3 | A4 | event re-check after a pot change; result on the card | C1 | `alt_agi/services/pot_changes.py` | loss limit reached → card says so |
| C4 | A4 | `get_pot_reviews` reports due-by-cadence per pot + pot channel id (confined write for alt-infra) | C1 | `alt_agi/services/pot_reviews.py`, `persons`/`profile` storage | per-template due test |
| D1 | A5 | `report_capability_gap` (MCP, ledger) + signals endpoint | P2 | `alt_agi/services/signals.py`, storage + migration | gaps grouped with counts |
| D2 | A5 | proposals ledger + outcome verdicts (IMPROVED / NO_EFFECT on the success measure) | D1 | `alt_agi/services/proposals.py`, storage | verdict after the window |

### Phase 3 — skills (alt-agi lane A6, after phase 2)
| ID | Task | Depends | Acceptance |
|---|---|---|---|
| S1 | `chief-brief` (narrative over `/v1/briefing`, `[SILENT]`-aware) | B1 | grounded; numbers from the briefing only |
| S2 | `chief-desk` (front door, read-only, points to the owner agent) | B1, R4 | no writes possible (tool set) |
| S3 | `staff-review` (monthly scorecards) | B3 | — |
| S4 | `product-discovery` (≤ 3 proposals, evidence-grounded, dedupe, reads past verdicts) | D1, D2 | proposals cite signal records |
| S5 | `pot-preopen` + persona cadence in `profile-review` / `profile-feedback` | C2, C4 | silent when clean |
| S6 | per-pot delivery (send_message or per-pot cron jobs per V1) | V1, C4 | each pot's review lands in its channel |

### Phase 4 — alt-infra and alt-backend (parallel with phases 2–3)
| ID | Owner | Task | Depends |
|---|---|---|---|
| I1 | I | one bot per role (multiplex), channels, sidebar categories, headers, notification rules, `/whois` | V2, R2 |
| I2 | I | `@chief` deterministic fallback brief / wrap / decision cards from `/v1/briefing` | B1 |
| I3 | I | pots → private channels reconciliation; DM and channel ids → cron placeholders | C4, R3 |
| I4 | I | control executor: on the owner's ✅, `podman exec … python -m app.orb_control …`; render its JSON on the card (go-live is a readiness card only) | K1 |
| I5 | I | `#engineering` PR mirror; `#product`, `#research`, `#desk` | — |
| I6 | I | HolmesGPT MCP → alt-agi with the `holmesgpt` principal | B4 |
| K1 | B | ✅ merged (alt-backend PR #93; ships after Monday's session): `python -m app.orb_control <pause|resume|kill|go-live|status>` run by the executor via `podman exec`; `orb_control_events` (migration 0082); go-live → `GO_LIVE_DISABLED` | — |
| K2 | B | ✅ merged (alt-backend PR #94; ships after Monday's session): desk events `altoguarda.desk-event.v1` (`contracts/desk-events.schema.json` in the image): `session.start`, `session.go_nogo`, `entry.filled` (dedupe by `position_id`), `exit.filled`, `session.halt`, `session.eod`; decimals as strings; halts page through the alert path | — |

### Phase L — live acceptance (each proven before the next; the owner watches)
| ID | Journey |
|---|---|
| L1 | a normal trading day: 2 posts + cards; every deliverable on time or reported missed |
| L2 | a persona day: day-trader pot pre-open brief, a reported fill trips the loss limit → card in its pot channel; an allocator pot stays silent |
| L3 | control: pause and resume ALT-ORB-01 from a card (after a clean session; alt-backend lands K1/K2 after Monday's session) |
| L4 | an incident rehearsal: `@sre` sees trading facts; impact in the thread |
| L5 | discovery: a capability gap → proposal → spec → build in the gate → verdict |
| L6 | a second owner's install with the same office (no lab) |

## Rollback

- Each alt-agi change is additive behind role and profile config.
- Removing a role profile or job brings back today's single-profile behaviour.
- alt-infra deploys are reversible by digest.
