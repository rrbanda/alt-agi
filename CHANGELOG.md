# Changelog

All notable changes to alt-agi are documented here.

## [Unreleased]

- Scope gate (spec 0010): during a merge of main into a `spec/`, `fix/` or `chore/` branch, the pre-commit check (`scope_gate.py --staged`) judges the change against the merge base `--range origin/main` uses after the commit (the branch's own changes, conflict resolutions included), so resolving a conflicting merge of main is no longer refused for main's files. Only when every merged commit is in the local `refs/remotes/origin/main`; otherwise (stale or missing origin/main, a merge of another branch, unrelated histories, an unusable MERGE_HEAD) it is judged against HEAD as before, and a stale / missing origin/main adds a hint to run `git fetch origin main`. The approval check still reads the files staged against HEAD. Tiers, areas, contracts, line caps, pre-push and CI are unchanged.
- Office run slot (spec 0009): a third run slot beside main and chat for the office skills (the chief role's `skills` in roles.yaml), begun only by a `CHIEF_PRINCIPALS` principal through `begin_run` (trigger `harness`) and bound to it — only that chief's reads, `calc` refs and writes resolve to it; it never blocks, and is never blocked by, main or chat runs; timeouts and the startup orphan sweep cover it; `/v1/agent/status` shows `office_run`; office runs count in `/v1/agent/value` and the chief scorecard. Every chief job needs a `subject` declared by a chief schedule entry in roles.yaml (`{job, deadline, subject}`; dedupe and deliverables per skill, subject and session). Chief's token stays `["read"]`: `POST /v1/intelligence` is admitted only while it holds its office run, held to provenance rules 1–7, grounding and run scope (its skill's AdvisoryAnalysis kind or a justified no-op; no findings, no capability gaps). New no-op rule `nothing_to_report` (a quiet whole-office `get_briefing` read of the run's session; fail closed — a `not_visible` or any other non on-time / late / pending deliverable is not quiet). Office jobs' deliverables are visible in the chief token's account environment; the scheduled-run missing / failed gauges match office jobs by subject and label them by job name. Fail closed: holmesgpt, the run reader, role and other non-agent principals resolve to no run (`report_no_op`, `end_run`, write tools, `calc` refs and evidence recording refused or skipped). Production `/mcp` admits chief and HolmesGPT; HolmesGPT may call only `get_ops_status` and `get_briefing` (as sre). **Rollout:** production refuses to start unless the chief token's `environments` hold exactly one account environment (`paper` or `live`, optionally plus `public`) — set it in alt-infra first. Hermes: chief's profile gains `get_briefing`, `get_role_scorecards` and its run tools; the default profile's read servers gain `get_briefing` / `get_role_scorecards`.

- Briefing and accountability (spec 0003): `GET /v1/briefing?session_date&role` — decisions waiting for the owner (stable id, what, why, deadline, safe default = do nothing, links: pot re-confirmations, drawdown triggers, experiment promotion / revert PRs, the paper → live readiness card, escalated finding issues, chat cards waiting), the session's deliverables (each roles.yaml job deadline against the run ledger: on time / late / missed / pending; retries count once; per-pot reviews and monthly feedback) and info per role (sre: kill switch, positions at risk, firing alerts). `GET /v1/agent/roles/scorecard?window_days` — per role: deliverables on time, verified rate, defects confirmed by automatic signals, experiment verdicts, approval health, tokens. MCP read tools `get_briefing` / `get_role_scorecards` (evidence-recorded, compact by default). Principals: `ALT_AGI_CHIEF_PRINCIPALS` (default `chief`; read-only everywhere, 403 `READ_ONLY_PRINCIPAL` on any write, not an agent principal) and `ALT_AGI_HOLMESGPT_PRINCIPALS` (default `holmesgpt`; confined read-only role: session today, freshness, ops alerts, pipeline and agent status, `/v1/briefing` as sre); the run reader also reads `/v1/briefing`. No token issued = nothing changes. Docs: `docs/concepts/briefing.md`.
- Persona cadence (spec 0004): every template declares a `Cadence` (pre-open, event re-check, post-close review if not clean, periodic weekly / monthly / quarterly; the default is the behaviour before). 08:45 ET scheduler job `profile.pre_open_checks` publishes the pre-open ProfileCheck of intraday pots; a holdings or idea change on a trading pot re-checks it and the change card carries the result (`check` diff line, before → now). `get_pot_reviews` adds per pot `template`, `cadence`, `due_by_cadence` and `channel_id`, plus top-level `due_by_cadence` lists. Pot channels: `PUT /v1/profiles/{id}/channel` (alt-infra bridge, `RUN_READER_PRINCIPALS`, only; admins 403), stored on the profile document. Same-day check re-runs now use a nanosecond `-r` suffix.

- Single-owner install: `ALT_AGI_OWNER_PERSON_ID` / `_DISPLAY_NAME` / `_PRINCIPALS` / `_STRATEGIES` / `_MATTERMOST_USER_IDS` — the owner's person record is created or updated from settings at every start; unsafe owner logins refuse production start. Engineer: `ENGINEER_REPO` (each install's own fork; default unchanged). Guide: `docs/guides/own-install.md`.
- Backups: a catch-up backup ~2 min after start when the most recent scheduled slot has no completed backup (alt-agi restarted across the slot, e.g. by deploys); `CatchUpDailyAtET` scheduler trigger.
- The agent office (spec 0002): role registry `agent-profiles/hermes/roles.yaml` (`chief`, `pm`, `analyst`, `coach`, `product` — persona, owned skills, MCP tool include lists, principal, `${CHANNEL_<ROLE>}` workspace, jobs and deadlines), loaded and validated by `alt_agi/agent_tier/roles.py` (every skill and job belongs to exactly one role). `export-hermes-config` also writes one Hermes profile per role (`DEST/roles/<role>/config.yaml` + `SOUL.md`, only the role's tools). `hermes-cron-sync --roles` runs each job in its role's profile and delivers it to the role's channel (an unset placeholder fails the sync), and replaces `altagi-pot-reviews` with a collision-proof `altagi-pot-<slug>-<hash>` job and a retry job (1/2/3 h later, for runs refused `busy`) per advisory pot, delivered to the pot's channel (`ALT_AGI_CRON_SYNC_TOKEN`, a read principal with no environments restriction, reads the pots; a malformed body fails the sync, a bad pot is skipped and reported; `--prune` only disables). Only pm and coach chat (their chat-slot principal); chief / product are `chat: none`. The shared `altagi-context` skill gains "The office" section. Deploy contract: `hermes_roles`. Without `--roles` nothing changes. Docs: `docs/concepts/agent-office.md`.
- Approval health: `GET /v1/persons/me/approvals` — chat actions, explicit cards approved vs declined or not written (from run outcomes), implicit entries, undos, approve rate and `rubber_stamp_risk`.
- Quarterly re-confirmation: `PersonaProfile.rules_confirmed_on` (set on create, rule change and `confirm_rules` / `POST /v1/persons/me/changes/confirm`, implicit tier); `get_pot_reviews.reconfirm` after 91 days; the weekly heartbeat asks once a week until confirmed.
- Discovery signals (spec 0005, migration 24): MCP `report_capability_gap(what, why, evidence_ids)` — an agent run's "asked for, cannot do" note, citing its own evidence (`agent_capability_gaps`); `GET /v1/product/signals?window_days` groups gaps, tool failures, refusals, unverified runs, approval health, not_measured, data gaps and findings with counts and record ids. Product proposals: AdvisoryAnalysis kind `PRODUCT_PROPOSAL` (`product_proposal` with a success measure on one signal); the `product_proposals` ledger grounds them (cited signal records exist, the measure's signal occurred), deduplicates by normalised hash and remembers rejections; the owner decides (`POST /v1/product/proposals/{id}/decision`, UI principal or admin, never an agent) and marks releases (`…/release`); an outcome verdict IMPROVED / NO_EFFECT follows the measure's window. Records and cards only — never a code or config change. MCP read tools `get_product_signals` and `list_product_proposals` (evidence-recorded, environment-filtered). Hermes: `report_capability_gap` on the `altagi_write` servers, the two read tools on the read servers.
- alt-infra's bridge lists pots (spec 0008): `GET /v1/profiles/reviews` joins the run-reader (`RUN_READER_PRINCIPALS`) allow-list, so the bridge can create each pot's private channel and record it (alt-infra I3). No new endpoint or field; environments still apply.
- Attention lists from the stored premarket gap scan: the decision check's neutral `on_attention_list`, and `get_habits` attention buys (buys the day the name was on the scan, their trips vs the others; days without a scan counted, not classified).
- Disposition ratio (Odean 1998) in `get_habits`: PGR, PLR and PGR/PLR from the book's lots and fetched closes on each sale day; days without a close are counted `unpriced`.
- Monthly feedback: skill `profile-feedback` (PROFILE_FEEDBACK from `get_habits`; a month with no activity is a justified no-op), begun per pot by the daily `altagi-pot-reviews` job on the month's first session (`feedback_due`). Advisory profiles take their skills from code (`ADVISE_SKILLS`). All pots together: `GET /v1/persons/me/overview` / MCP `get_person_overview` — combined holdings across pots and stated vs revealed risk.
- The drawdown plan, shown back: `ProfilePlan.drawdown_trigger_pct` / `drawdown_window_sessions` (the person's numbers); the daily check carries `plan:drawdown` when current holdings are that far below the window high; the decision check returns `your_plan` before a risk-reducing trade. Agent-set triggers must be stated by the person.
- Notes as journal entries: `record_note` / `POST /v1/persons/me/changes/note` (the person's own words, tags, symbol; implicit tier on `altagi_chat_journal`, undo within 24 h); `GET /v1/persons/me/changes?kind=&strategy_id=` and MCP `list_my_changes` read a person's cards.
- Guardrails: agent-written PROFILE_REVIEW / PROFILE_ANSWER / CHAT_NOTE text that reads as personal advice (should / recommend, a trade instruction, a size, "consider buying", suitability) is refused on write and at run verification; quoted text is exempt only when it appears in the run's own evidence. `tests/integration/test_guardrails.py` collects the person-facing boundaries.
- Targeted feedback: `GET /v1/persons/me/habits` / MCP `get_habits` — from a pot's own records over a window: FIFO round trips, holding time of winners vs losers (disposition), turnover, per-rule results of trips held while the rule was breached vs not; costs and attention buys named as not measured. chat-action 1.4.0: show numbers, ask what they make of it.
- Quiet daily review: `GET /v1/profiles/reviews` / MCP `get_pot_reviews` (per-pot stored checks over a window, review runs, `due`, `heartbeat_due`) and the Hermes cron job `altagi-pot-reviews` (weekdays 18:05 ET): one `profile-review` run per due pot (`begin_run` subject = the pot), `[SILENT]` on clean days, a one-line weekly heartbeat on the week's last session. Deploy: `alt-agi hermes-cron-sync --apply` adds the job.
- Check before a decision: `GET /v1/persons/me/decision-check` / MCP `check_decision` — the pot's own rules on the book as it would be after a considered trade (latest close, cash, an idea with the planned hold and the written reason), against fetched facts; returns what the trade would make worse or create, data gaps, `reason_missing`, `needs_quantity`. Read-only, owner only, never a recommendation. chat-action 1.3.0: ask for their read first.
- Onboarding: `GET /v1/onboarding` / MCP `get_approach_menu` — the same notice, interview questions and approach menu (time needed, what can go wrong, sourced base rates for active styles) for everyone, never ranked; `create_pot` / `POST /v1/persons/me/changes/pot` creates an advisory pot from the person's pick with their `plan` (purpose, loss scenario, drawdown plan) in their own words. Agent-written rules may only carry numbers the person stated (`THRESHOLD_NOT_STATED`).
- Diff-card pot changes (migration 23): a person changes their own advisory pots — rules and label, holdings (positions, cash, fills), ideas, journal decisions — through `POST /v1/persons/me/changes/{profile|holdings|idea|decision|undo}` and the chat MCP tools `change_profile`, `change_holdings`, `change_idea` (explicit tier, behind Hermes' approval on `altagi_chat_write`) and `record_decision`, `undo_change` (implicit tier, new trusted `altagi_chat_journal` server; undo within 24 h). Every change names the `old` value it replaces; a stale one → 409 `STALE_CHANGE` with the current value. Changes are logged in `person_changes`; a chat-action run begun with `subject=<pot>` is scoped to that pot and verified by its change. ALT-ORB-01 cannot be changed this way.
- Persons and money pots (migration 22): `PUT /v1/persons/{id}` (admin) maps a person to the principals that act for them and the autonomous strategies run for them; a profile names its `owner` (an existing person) and a pot `label`. `GET /v1/persons/me` and MCP `get_my_pots` resolve the person from the authenticated principal, never from agent text, and list their pots (autonomous strategies + owned advisory profiles). One principal acts for one person (409).
- `ALT_AGI_RUN_READER_PRINCIPALS` (default `altinfra-bridge`): a confined, read-only role for alt-infra's Mattermost bridge — the agent run ledger and single records only — to post public-profile job summaries (#trading) and chat-action approval outcomes (#decisions).
- Hermes cron results to Mattermost: account-profile jobs post their result (job, verdict, ≤ 2 lines of numbers, run id) and failure notices to the home channel (#trading) via Hermes `deliver: mattermost`; `hermes-cron-sync` switches live `local` jobs. Public-profile jobs stay local.
- Pi engineer: runner-written status comments on the handoff issue (started / PR opened / declined / failed; no mentions, no logs); allowlist gains `POST issues/{n}/comments`.
- MCP SDK 2.x (`mcp>=2.4,<3`): alt-agi's `/mcp` server now answers `server/discover` at protocol 2026-07-28, so Hermes' SDK 2.x client connects modern with no legacy fallback (the legacy `initialize` handshake still works). Tool input/output schemas unchanged apart from the SDK no longer emitting cosmetic `title` keys.
- Chat writes with a human in the loop: Hermes' Mattermost platform gets the chat principal's MCP servers
  (`altagi_chat` reads + run registration; `altagi_chat_write` = `create_experiment` /
  `publish_advisory_analysis` behind Hermes' own approval gate, `trust: untrusted`,
  `approvals.approvers: ${MATTERMOST_APPROVERS}`). alt-agi adds the `chat-action` skill (kind `CHAT_NOTE`),
  `ALT_AGI_AGENT_CHAT_PRINCIPALS` (default `hermes-chat`, added to the `AGENT_PRINCIPALS` default) and a
  separate chat run slot so a chat action never blocks a scheduled run. Deploy: a `hermes-chat` token
  (`["write"]`, `["paper"]`) as `ALT_AGI_HERMES_CHAT_TOKEN` on the Hermes pod, and `MATTERMOST_APPROVERS`.
- Pi engineer: the engineer agent's engine moves to the Pi coding-agent harness (image
  `ghcr.io/rrbanda/alt-agi-engineer`, stdlib runner `alt_agi/engineer/`, deploy contract). The
  safety envelope is unchanged.
- Removed the Hermes ENGINEER instance (`agent-profiles/hermes/altagi-engineer/`, `export-hermes-config --instance engineer`,
  `hermes-cron-sync --instance engineer`, `ALT_AGI_ENGINEER_AGENT_*`) right away, to avoid two engineers in the repo.

### Changed

- **Agent runs**: the reviewed skill text now travels in the Hermes `/v1/runs` `instructions` field (after alt-agi's system instructions, in a delimited `<alt_agi_skill>` block); `input` carries only the task and the run arguments. The dead `skill_view` fallback is removed; a run whose SKILL.md is missing is refused before the gateway is called
- **Hermes profile**: `agent.run_budget_seconds: 870` — a second wall-clock guard under `AGENT_RUN_TIMEOUT_SECONDS` (900)
- **Post-close import** moved to `services/post_close_import.py` (a backend data import, not agent work; `agent_tier/post_close_import.py` is a shim)

### Removed

- **Direct LLM calls**: alt-agi no longer calls any model itself (LLM work runs in the agent harness; catalyst judgment is the Hermes `catalyst-review` skill). Removed the shadow LLM extractors (`alt_agi/extractors/`, `/v1/extractors/{runs,tasks}`, `alt-agi extractor-eval`, the `llm_*` catalyst shadow fields and `llm_shadow_*` metrics) and the optional Nemotron Decision catalyst classifier (`model_id: nemotron-assisted`). Catalyst type is always the deterministic keyword / 8-K item classification; the `KEYWORD_MATCH` limitation text changed accordingly. `ALT_AGI_EXTRACTOR_*`, `ALT_AGI_PIPELINE_NEMOTRON_URL` and `ALT_AGI_PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD` are accepted and ignored (startup logs a note). The `extractor_runs` table is kept as history and still aged out by the `agent_audit` purge
- **Agent token budget**: `ALT_AGI_AGENT_DAILY_TOKEN_BUDGET` / `ALT_AGI_AGENT_MAX_TOKENS_PER_RUN`, the 429 `AGENT_BUDGET_EXHAUSTED` refusal, budget skips, `runtime.over_token_cap`, the `altagi_agent_budget_*` / `altagi_agent_runs_over_token_cap` metrics and the `AltAgiAgentBudgetExhausted` alert. The old env vars are ignored (startup logs a note). Token usage is still recorded and reported; `/v1/agent/status` keeps its `budget` object with constant limit fields (`unlimited: true`)

### Added

- **Personas (advisory profiles)** — alt-agi serves any trader or investor besides ALT-ORB-01
  (`docs/concepts/personas.md`). A profile is data: a template (day / swing / event / options /
  futures trader, short seller, premium seller, fundamental / income / allocation / tactical /
  retirement investor, advisor household) plus typed rules, set with `PUT /v1/profiles/{id}`
  (UI principal or admin, never an agent). The person's records: `EQUITY_BOOK`, `PROFILE_IDEA`,
  `PROFILE_DECISION`, `PROFILE_OUTCOME`. Public facts (closes, trend, earnings, dividends, SEC filings,
  halts, macro prints) are fetched by alt-agi, never typed in. A deterministic `ProfileCheck` per
  profile at 16:05 ET (deterministic producers only); agents read it with the MCP tool `get_profile`;
  skills `profile-review` (a clean check is a justified no-op) and `profile-copilot` (`mode=profile`).
  ALT-ORB-01 is the only builtin and the only gate, defined in code; its pipeline, MCP tools and
  reports are unchanged. No broker credentials in alt-agi. Run dedupe is per skill, day and strategy.
- **Engineer agent** (`agent-profiles/hermes/altagi-engineer/`, `docs/concepts/agent-engineer.md`): a second Hermes instance with its own profile, skills `fix-pr` (a fix PR for each `agent-finding` issue a human labels `agent-fix`) and `skill-graduation` (proposes the public profile's self-written skills as reviewed skills), and cron jobs. Output is PRs labelled `agent-pr` (≤ 2 open, one per run, never merged by the agent); no alt-agi access; guarded by the `protect-main` ruleset and the profile's `approvals.deny` globs. `export-hermes-config` and `hermes-cron-sync` take `--instance engineer`; `python -m alt_agi` runs the CLI without the console script
- **Skip-lever counterfactuals**: `POST /v1/analytics/levers/skip-replays` is open only to the `EXPERIMENT_RUNNER_PRINCIPALS` and the runner role. It stores the alt-backend drift monitor's nightly BAR_MODELED replay of breakouts that `catalyst_veto` / `eligibility_exclusion` vetoed, as a SKIP_REPLAY snapshot (paper, SHADOW_SIMULATION, deterministic id). The lever registry turns these into value verdicts for the skip levers (`value_source: replay`; effect = minus the simulated gross P&L), replacing NOT_MEASURABLE once replays exist
- **SIGNALS import**: the best-effort post-close import (deterministic id, bounded retries, alongside DECISION) stores alt-backend's SIGNALS snapshot, which has every breakout with its refusal reason and the levers on sizing refusals. The lever registry reports `n_blocked_entries` (entries a lever took below the minimum size) and `n_skipped_signals` (catalyst veto / eligibility exclusion). The Operator Copilot answers "why skipped" from it
- **Lever guard alert**: the `experiment-promoter` role may POST `/v1/ops/alerts/worker` (also needs `ALT_AGI_WORKER_ALERT_PRINCIPALS`)

### Fixed

- `python -m alt_agi.cli` ran the CLI before the Hermes commands were registered (the `__main__` guard sat mid-file)
- Docs: the monitoring page linked the alert rules outside the docs tree (`mkdocs build --strict` failed)
- **Catalyst veto**: 8-K item 3.01 (`DELISTING`) is observe-only too, because voluntary exchange transfers and debt-series notices file it
- **Debrief on no-fill days** does not wait for a TRADE_OUTCOME the worker never publishes. The TRADE_OUTCOME lookup now accepts account-sourced rows only
- **Operator Copilot is read-only server-side**: in an operator-copilot run every MCP write tool except `publish_advisory_analysis` is refused, and REST provenance refuses any write citing the run except its AdvisoryAnalysis COPILOT_ANSWER. This includes NOT_RUNNABLE experiments, which the per-run cap did not count
- **Catalyst veto false positives**: `OFFERING_PRICED` (424B1/4/5) and Form 25 (`DELISTING_FORM25`) are now observe-only (reported in `observed`, no veto), because EDGAR does not say whether they concern equity or a debt series. A whole-request time budget of 12 s (under the worker's 20 s) applies, and a past session is evaluated as of its close
- **Gate / lever verdict statistics**: HELPS/HURTS now also need at least 30 doubtful trades (gate) and at least 10 sessions with a non-zero effect (gate and levers). The bootstrap over mostly-zero session effects was anti-conservative
- **Playbook validation** rejects `not_backtestable` and `fidelity_ok: false` parameters, like overrides
- **Playbook forward windows** with no regime session (runner `NO_REGIME_SESSIONS`) mark the window checked; no attempt is consumed
- **Explain-my-day**: the post-close import waits, without consuming attempts and capped by the cutoff, for the worker's TRADE_OUTCOME before the debrief runs
- An empty DECISION / SIGNALS export is retried (bounded), not terminal. Copilot quota is consumed only when a run actually starts
- **Regime playbooks**: `variant.playbook = {when, set}` with empty overrides. The catalog has an optional `playbook` block (conditions, params, max_set). Validation, dedupe (the digest includes the playbook), claim payloads (primary and forward: baseline without the playbook), promotion and reversal items, `changed_params` across fidelity, provisional and baseline checks, the MCP `create_experiment` `variant.playbook`, and `change.regime_condition` on the proof card. Skills explain when to propose one
- **`GET /v1/market-data/catalyst-vetoes`**: intraday catalyst veto for the ORB worker's remaining candidates. It is deterministic and uses SEC EDGAR submissions only. Filings accepted since the previous close veto the symbol when they are negative catalysts: OFFERING_PRICED (424B1/4/5, ignored for SIC 6000–6299 financials), OFFERING_REGISTERED (S-1/F-1), UNREGISTERED_EQUITY_SALE (8-K 3.02), DELISTING (8-K 3.01, Form 25), NON_RELIANCE (8-K 4.02), BANKRUPTCY (8-K 1.03), LATE_FILING (NT 10-K/10-Q/20-F). Results are cached 90 s per symbol. A symbol that cannot be checked is UNAVAILABLE and is not vetoed. Lever `catalyst_veto` was added to the registry. The SEC adapter now caches every ticker from one company_tickers.json download and adds `fetch_submissions` (filings plus issuer SIC).
- **Operator Copilot**: `POST /v1/copilot/requests {"mode": "ask"}` runs the read-only `operator-copilot` skill. It answers operator questions about sessions, trades, skipped symbols, AI levers, the gate value and experiments strictly from records read in the run (grounded numbers; `NO_DATA` for gaps). It cannot create experiments (per-run cap 0) and cannot list proposals. Same principals, blackout, limits and redaction as the Strategy Copilot
- **`GET /v1/analytics/levers` + MCP `get_lever_registry`** — AI lever registry: every alt-agi lever on ALT-ORB-01 entries with its bound, observed mode and a per-lever value verdict (COLLECTING / HELPS / HURTS / NO_DETECTABLE_EFFECT / NOT_MEASURABLE) from the worker's recorded `lever_effects`; the intelligence-gate check now reads the `doubtful_sizing` lever (applied vs off) from 0079+ records
- **`TradeSignal` typed output** — entry price, stop loss, target, max position fraction, signal expiry; use `typed_output_type: "TradeSignal"` to publish actionable signals consumable by any execution engine
- **`PositionSizeRecommendation` typed output** — per-symbol suggested allocation, max allocation, risk budget consumed, methodology
- **`GET /v1/risk/status`** — kill switch / halt signal; strategy engines should poll this before entering positions; set `ALT_AGI_TRADING_HALTED=true` to activate
- **`GET /v1/risk/position-size`** — ATR-based Kelly-fraction position sizing; params: `symbol`, `account_equity`, `risk_pct`, `atr`, `entry_price`
- **`GET /v1/intelligence/export`** — bulk JSONL export for offline analysis; params: `strategy_id`, `skill_name`, `days`
- **`updated_since` filter on `GET /v1/intelligence`** — incremental sync; returns only records created or updated after the given timestamp; eliminates need to track IDs manually
- **`GET /v1/analytics/timeseries`** — session-level time-series for dashboard charting; params: `skill`, `field`, `strategy_id`, `days`; returns `{date, value}[]`
- **`GET /v1/market-data/intraday`** — 1m/5m/15m/30m/60m intraday OHLCV bars via yfinance; params: `symbol`, `interval`, `days`
- **`GET /v1/market-data/earnings-calendar`** — earnings dates and EPS estimates via yfinance; params: `symbols`, `days`
- **`GET /v1/market-data/economic-calendar`** — FOMC meeting dates and scheduled high-impact events (FRED); params: `days`
- **Prometheus `/metrics` endpoint** — via `prometheus-fastapi-instrumentator`; custom gauges: `altagi_pipeline_last_run_seconds`, `altagi_db_row_count`, `altagi_adapter_cache_hits_total`
- **LLM provider adapter** — config `ALT_AGI_LLM_PROVIDER=hermes|openai|anthropic|ollama`; previously Hermes was the only option; now any OpenAI-compatible endpoint can serve as the agentic tier
- **Rate limiting** — `slowapi` token-bucket; 100 req/min for analytics endpoints, 1000 req/min for reads; configurable via `ALT_AGI_RATE_LIMIT_ANALYTICS` and `ALT_AGI_RATE_LIMIT_READS`
- **Startup config validation** — warnings logged at boot for all unset optional vars; raises on invariant violations (e.g., `ENVIRONMENT=production` with empty `API_TOKEN`)
- **`docs/quickstart.md`** — 5-minute getting-started guide with complete working examples
- **`CONTRIBUTING.md`** — dev setup, test instructions, skill authoring guide, typed output authoring guide, PR checklist
- **`SECURITY.md`** — responsible disclosure, production hardening checklist, known limitations
- **Architecture diagram** in README.md (Mermaid)

### Fixed

- **`POST /v1/analytics/portfolio` field normalization** — analytics functions internally used `price`/`quantity`; endpoint now accepts both `price`/`quantity` and `current_price`/`qty` field names, normalizing before passing to analytics functions; previously sent a 500 KeyError on correctly-typed PortfolioPosition input

### Changed

- **`structlog` JSON output in production** — `ConsoleRenderer` swapped for `JSONRenderer` when `ALT_AGI_ENVIRONMENT=production`; structured logs compatible with Loki, Datadog, CloudWatch
- **`ALT_AGI_CORS_ORIGINS` default changed from `"*" to `""`** — cross-origin requests are now blocked by default; set explicitly to your dashboard origin; prevents any site from making authenticated requests if a token leaks in a browser session

---

## [0.2.0] — 2026-11-xx

### Added

- `PremktScanResult` typed output — pre-market gap scanner candidates, published before 09:28 ET
- `PerformanceEvaluation` typed output — closed-trade statistics with Sortino, Calmar, VaR, IR
- `GET /v1/premarket-scan` — convenience endpoint for alt-backend to fetch pre-market universe
- Hermes pipeline trigger sends 3 sequential skill-matched prompts (was 1 broad prompt)
- SKILL.md `required_environment_variables` block — Hermes prompts for missing vars at session start
- `scripts/smoke_test.sh` — bash curl coverage for all 43 endpoints

### Fixed

- SKILL.md `description` fields trimmed to ≤60 chars (Hermes system prompt token budget)
- `POST /v1/import/backend` smoke test now accepts both success and degradation responses

## [0.1.0] — 2026-10-xx

Initial release:

- FastAPI REST service with DuckDB embedded persistence
- Two-tier intelligence architecture: deterministic (always) + Hermes LLM (optional)
- 8 typed output types: MarketRegimeAssessment, CatalystAssessment, CandidateRanking, PortfolioContext, StrategyProfileRecommendation, ExecutionProfileRecommendation, ExperimentSpecification, ExperimentResult
- Source type isolation (LIVE_ACTUAL / PAPER_ACTUAL / PUBLIC_OBSERVATION)
- Evidence chain on every record
- SSE push stream at `/v1/session/stream`
- 233 tests (57 contract, 130 unit, 46 integration)
