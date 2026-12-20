# Changelog

All notable changes to alt-agi are documented here.

## [Unreleased]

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

- **Equity book**: `POST /v1/snapshots` with `snapshot_type=EQUITY_BOOK` stores a read-only equity account (cash, positions, fills the brokerage already reported) under a strategy_id. The payload rejects orders and buying power. It is paper or live account data, hidden from public reads, and the opening-range chain does not rank it.
- **Profile decision and outcome**: `PROFILE_DECISION` records an action the person already took or declined (an optional brokerage order id is a reference only). `PROFILE_OUTCOME` joins that decision to fills already in the equity book over `window_start`/`window_end`. Realized P&L is computed on read. ALT-ORB-01 still uses SIGNALS, DECISION and TRADE_OUTCOME, and its lever and gate reports are unchanged. `GET /v1/agent/value` adds `profile_outcomes`: `COLLECTING` until the window ends, then `SCORED` from closed outcomes. Open outcomes are excluded.
- **Profile skill host**: `begin_run` accepts a skill only when the stored profile lists it. `profile-note` is the host fixture (`PROFILE_NOTE`, or `report_no_op` when the cited record is clean). `profile-copilot` publishes `PROFILE_ANSWER` via `POST /v1/copilot/requests` with `mode=profile` and `strategy_id`. It does not reuse `COPILOT_ANSWER` or the experiment loop. An advise profile's reads stay on that `strategy_id`.
- **Discretionary day trader**: builtin profile `ALT-DISC-01` (intraday momentum, gap-and-go, advise). A `SessionHazard` record is computed from stored fills and given halt, earnings and filing facts against the profile's loss limit and hard-stop names. `session-plan` and `session-review` publish advisory notes for that profile. A session that stood down with no fill is a clean `report_no_op`. ALT-ORB-01 does not list these skills, and the hazard is not an operational opening-range type.
- **Swing trader**: builtin profile `ALT-SWING-01` (swing trading, trend continuation, advise). A research snapshot stores the idea (thesis, intended hold, invalidation). A `HoldCalendar` keeps events inside that hold and an overnight gap when prior close and the next open are supplied. `idea-review`, `book-review` and `exit-review` are the skills. An empty book with no event inside the hold is a clean `report_no_op`.
- **Event-driven trader**: builtin profile `ALT-EVENT-01` (earnings trades, advise, always flat into the event). An `EventExposure` stores that rule, whether a position is open, and past moves supplied to the builder. `event-brief` reports a no-op when the book is already flat. Take or fade is left as judgment when the profile does not require flat.
- **Short seller**: builtin profile `ALT-SHORT-01` (catalyst short, advise). A research snapshot stores the thesis and cover trigger and rejects a locate or a borrow fee. A `CoverNote` reads whether that symbol is still short. `short-thesis` and `cover-review` do not call the opening-range catalyst veto. A flat book is a clean `report_no_op`.
- **Index futures day trader**: builtin profile `ALT-FUT-01` (intraday index futures, opening drive, advise, CME). A `FuturesSession` states the overnight, the cash window, and closed minutes around macro prints the builder is given. `futures-session-brief` and `futures-session-review` are not the equity session skills. The equity premarket scan and the opening-range ranking do not run for this strategy_id. A book with no position and no fill in the session is a clean `report_no_op`.
- **Option contract on the book**: an equity-book position or fill may carry an `OptionContract` (OCC symbol, underlying, expiry, right, strike, multiplier). The symbol stays the underlying. An OCC string in the symbol is still rejected. Greeks, IV, and an option chain are rejected. Option fills use `buy_to_open`, `sell_to_close`, `sell_to_open`, and `buy_to_close`.
- **Directional options trader**: builtin profile `ALT-OPT-01` (long options or debit spreads, advise). `OptionExposure` sums premium already paid on long options and keeps events that fall on or before expiry. The profile loss limit is the premium budget. `structure-review` does not choose a strike. No long option is a clean `report_no_op`.
- **Premium seller**: builtin profile `ALT-PREM-01` (covered calls, cash-secured puts, or short premium, advise). `PremiumCycle` marks a short call uncovered when shares held are below the assignment size, and marks the cycle blocked when a supplied event falls inside it. `cycle-review` does not read IV or buying power. A covered cycle with no event inside it is a clean `report_no_op`.
- **Fundamental investor**: builtin profile `ALT-FUND-01` (style Quality, advise). A research snapshot stores the thesis, the named benchmark, and the maximum weight. `FundamentalReview` copies the thesis unchanged and flags a newer filing, guidance date, or earnings date, a weight past that maximum, and the result against the benchmark. `thesis-review` and `holdings-review` do not rate the name or name an order. A book that does not hold the symbol is a clean `report_no_op` for holdings-review.
- **Equity-income investor**: builtin profile `ALT-INC-01` (dividend investing, advise). `IncomeReview` sums dollars per share whose ex-date is inside the trailing year and compares that sum with the stored minimum. It does not divide by a price. `income-review` is a clean `report_no_op` when the minimum was met.
- **Asset allocator**: builtin profile `ALT-ALLOC-01` (strategic asset allocation, advise). A position may name `instrument_class` `equity`, `bond`, or `etf`; unset stays a listed equity. `AllocationDrift` compares book weights with the stored targets and bands. A sleeve with no target is outside the band. `rebalance-note` is a clean `report_no_op` when every sleeve is inside its band.
- **Tactical allocator**: builtin profile `ALT-TACT-01` (tactical asset allocation, advise). A research snapshot stores the risk ETF, the defensive ETF, the lookback, and the threshold. `TacticalSignal` is stay when the trailing return of the daily closes is above that threshold, rotate when it is not, and unspecified when the closes do not cover the lookback. It is not a market-regime assessment. `allocation-review` is a clean `report_no_op` when the rule says stay.
- **Retirement investor**: builtin profile `ALT-RET-01` (the fixed allocation they fund, advise). The equity book accepts a contribution or a withdrawal as cash already in the account. `PlanCheck` compares this month's contributions and the long holdings with the stored plan. `plan-check` names a symbol only when it is already on the plan or already in the book. On plan is a clean `report_no_op`.
- **Investment advisor**: builtin profile `ALT-ADV-01` (the client's style, per household, advise). A research snapshot links each account to one existing investor profile. `HouseholdReview` is clean when every linked account supplied a clean check. An advisor read may name a linked profile. A trader profile and the opening-range gate stay outside that read. `household-review` is a clean `report_no_op` when the household is clean.
- **Paper book and profile reviews**: at 16:02 ET a read-only Alpaca paper account can be stored as one advise profile's equity book when the strategy id, paper credentials, and the expected account number are set. The import does not run as the anonymous test identity, does not read a live host, and does not read an account number other than the one configured. No order is sent. A profile's review runs on demand and only once that day's 16:05 check is stored; alt-agi does not start it itself (it would take ALT-ORB-01's run slot).
- **Futures and options checks**: the futures plan records the root and the macro-print times, and the option calendar records events through expiration. `profile.checks` writes `FuturesSession` from the plan, the profile's blackout, and the book, and writes `OptionExposure` and `PremiumCycle` from the calendar and the contracts already on the book. A missing book leaves the check unpublished.
- **Session, hold, and event checks**: the discretionary session sheet, the swing idea's events and trend, and the event card are stored research. `profile.checks` writes `SessionHazard`, `HoldCalendar`, and `EventExposure` from those facts and the book. A hard-stop halt stands the session down. An event inside an open hold is not a clean calendar. A flat book into an event the profile must be flat for is a clean exposure.
- **Profile checks**: `profile.checks` runs at 16:05 ET on NYSE trading days and stores the deterministic check for an advise profile from snapshots already on file (`PlanCheck`, `CoverNote`, `HouseholdReview`, `AllocationDrift`, `FundamentalReview`, `IncomeReview`). The short seller's cover note is stored from the thesis and the book. The tactical signal is stored from the daily closes of the risk ETF named on the rule; with no closes the signal is left unpublished. Allocation drift and the fundamental review use the mark recorded on each long position, and the thesis review uses the filing, guidance, and earnings dates recorded on the thesis. The income review uses the payouts recorded on the policy, in dollars per share. A missing mark, fact set, or payout list leaves that check unpublished. The opening-range poll does not run this job, and the gate profile is skipped.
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
