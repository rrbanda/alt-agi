---
title: Machine catalog
description: Endpoints a worker or a script calls. A person uses Mattermost, not these routes.
---

# Machine catalog

A person does not call these routes. Hermes does, and so does alt-backend. The journeys are in the [README](../../README.md).

## Decision-grade intelligence (deterministic pipeline)

| Feature | What you get | Where |
|---|---|---|
| Premarket scan | Gappers with relative volume, from 08:00 ET, with a late re-scan from 09:15 | `GET /v1/premarket-scan` |
| Market regime | Direction, structure, volatility and tail scenarios, premarket and refreshed at the open | `MarketRegimeAssessment` |
| Event calendar | FOMC, CPI, PPI, NFP, GDP, PCE, OPEX / triple witching, early closes, earnings timing | `EventCalendar`, `GET /v1/market-data/event-calendar` |
| Eligibility | Per-symbol hard exclusions (halts, splits within 2 sessions, price, liquidity), with halts re-checked every 5 minutes | `EligibilityAssessment`, `GET /v1/market-data/eligibility` |
| Catalyst research | 8-K and news catalysts classified by deterministic keyword / 8-K item rules (LLM review is the agent's `catalyst-review`) | `CatalystAssessment` |
| Candidate ranking | `approved` / `doubtful` tiers with predicted return, still published (marked degraded) when an input fails | `CandidateRanking` |
| Intraday catalyst veto | SEC-filing veto on the order path: 8-K 4.02 / 1.03, S-1 / F-1 and NT filings veto. 424B prospectuses, 8-K 3.01 / 3.02 and Form 25 are observe-only. Skip-only, and a symbol that cannot be checked is not vetoed | `GET /v1/market-data/catalyst-vetoes` |
| Point-in-time reads | Any read replayed as of an instant, including supersession and quarantine | `known_at=` on intelligence, snapshot and scan reads |

## AI agent tier (post-close, off the order path)

| Feature | What you get | Where |
|---|---|---|
| Nightly schedule | Session debrief, regime review, catalyst review, pipeline audit and strategy optimization, 16:15–16:40 ET | `GET /v1/agent/status`, `GET /v1/agent/runs` |
| Explain my day | A plain-English reason for every entered or skipped trade, checked against the recorded outcome and P&L | `GET /v1/session/{date}/explanations` |
| Pipeline audit → issues | High-severity public defects filed automatically as GitHub issues by a host-side filer; alt-agi holds no GitHub token | `GET /v1/agent/findings` |
| Strategy Copilot | Turns a plain-English idea into at most 3 catalog-validated experiments | `POST /v1/copilot/requests` (`mode: "propose"`) |
| Operator Copilot | Answers an operator question from recorded data only, citing every record | `POST /v1/copilot/requests` (`mode: "ask"`) |
| Profile Copilot | Answers one question about the caller's own advisory pot | `POST /v1/copilot/requests` (`mode: "profile"`) |
| Value report | `COLLECTING` / `VALUE_SHOWN` / `NO_VALUE_YET`, from automatic signals only | `GET /v1/agent/value` |
| Learning (Hermes-native) | Hermes memory, background review and its own skills, auto-applied, in an account profile and a public-only profile; alt-agi keeps public outputs clean (account-profile runs count as non-public) and tracks tool failures | `GET /v1/agent/value` (`tool_failures`) |
| Engineer agent (Pi) | Human-gated PRs: a fix for each agent-finding issue a human labels `agent-fix`, and a public skill proposed for review. It never merges and it never calls alt-agi | PRs labelled `agent-pr` ([details](docs/concepts/agent-engineer.md)) |
| Typed MCP tools | 56 tools: no raw SQL, no generic HTTP, writes limited to advisory outputs and run registration | `/mcp` (streamable HTTP) |

## Experiment loop (agent proposes, deterministic code decides)

| Feature | What you get | Where |
|---|---|---|
| Parameter catalog | The backtestable parameters published by the alt-backend runner, with bounds and fidelity | `GET /v1/experiments/catalog` |
| Rigorous verdicts | Paired-by-day t-test, minimum trades, IS/OOS split, drawdown and Sharpe guards, and agreement across every fidelity corner | `GET /v1/experiments/{id}` |
| Replication | IMPROVED results re-run on a non-overlapping window, pinned to the same engine digest | experiment lifecycle |
| Proof cards | A deterministic evidence card per experiment, also rendered as a PR body | `GET /v1/experiments/{id}/proof` |
| Promotion and reversal | The promoter opens PRs and forward-monitors merged changes; a revert PR is opened if a change turns out worse | `GET /v1/experiments/{promotions,reversals}` |

## Measuring the AI levers

| Feature | What you get | Where |
|---|---|---|
| Lever registry | Every way alt-agi changes an entry, its bound, its observed mode, and a bootstrap verdict on whether it helps | `GET /v1/analytics/levers` |
| Intelligence-gate value | Does the approved / doubtful gate beat trading without it? | `GET /v1/analytics/intelligence-gate` |
| Skip-lever replays | Vetoed symbols measured through nightly counterfactual replays | `POST /v1/analytics/levers/skip-replays` |

## Data and analytics

| Feature | What you get | Where |
|---|---|---|
| Market-data proxies | 13 endpoints (daily / intraday bars, regime inputs, SEC filings, news (Marketaux, else a relevance-filtered Yahoo headline RSS fallback), ETF flow, gap scanner, sector breadth, earnings and economic calendars, event calendar, eligibility, catalyst vetoes), each reporting `data_errors` and `data_status`, so a provider failure is never mistaken for "no news" | `GET /v1/market-data/*` |
| Deterministic analytics | Market, ranking, portfolio, execution and performance metrics (win rate, expectancy, drawdown, Sortino, VaR, Calmar) | `POST /v1/analytics/*` |
| Snapshots | Observation records (candidates, executions, performance, trade outcomes, decisions) with provenance | `/v1/snapshots` |

## Operations

| Feature | What you get | Where |
|---|---|---|
| Kill switch | A persisted halt flag, restored at startup and audited; consumers treat any non-200 as halted | `/v1/risk/{status,halt,reinstate,halt-events}` |
| Dashboard API | A single-call session dashboard, history, a date picker and a live SSE stream | `/v1/session/{today,history,dates,stream}` |
| Freshness | Expected premarket records checked against their ET deadlines | `GET /v1/ops/freshness` |
| Ops alerts | Alertmanager and worker alerts stored and pushed to the UI | `GET /v1/ops/alerts`, SSE `ops_alert` |
| Metrics | Prometheus `altagi_*` metrics plus 23 alert rules | `/metrics`, [`deploy/alerts/alt-agi.rules.yml`](deploy/alerts/alt-agi.rules.yml) |
| Backups and retention | Daily `EXPORT DATABASE` backups. The daily retention purge runs only after a same-day backup and never deletes actual paper/live data | `/v1/db/{backup,backups,purge,stats}` |
| Audit trails | An append-only admin audit log and quarantine log | `GET /v1/audit/admin`, `/v1/quarantine/*` |

---

## How a strategy uses it

The worker reads alt-agi at fixed points around the open. Every read **fails open**, and the worker
never waits on alt-agi or reads agent output.

| Input | Endpoint | Effect on the worker |
|---|---|---|
| Premarket scan | `GET /v1/premarket-scan?session_date=` | Supplies the candidate universe |
| Eligibility | `GET /v1/intelligence?typed_output_type=EligibilityAssessment&...` | Hard exclusion (worker flag `ALTOGUARDA_ORB_ELIGIBILITY_EXCLUSIONS`) of halted, recently split, sub-$5 or illiquid symbols; halts re-checked every 5 min |
| Market regime | `GET /v1/intelligence?typed_output_type=MarketRegimeAssessment&...` | Size factors, credited only where they cut deeper than the strategy's own regime rule |
| Candidate ranking | `GET /v1/intelligence?typed_output_type=CandidateRanking&...` | In `active_paper`: doubtful entries trade ×0.5, and approved entries scale by predicted return within [0.8, 1.0]; a model-fallback haircut (×0.85) applies when the session is already busy. All levers are reduce-only and attributed per entry, with the kill switch `ALT_AGI_LEVERS_ENABLED` and per-lever `ALT_AGI_LEVERS_DISABLED` on the worker |
| Intraday catalyst veto | `GET /v1/market-data/catalyst-vetoes?symbols=` | Skip-only SEC-filing veto |
| Event calendar | `GET /v1/market-data/event-calendar?session_date=` | Logged only |
| Trade outcomes | `POST /v1/snapshots` (`TRADE_OUTCOME`) after the close | Feeds the debrief, the explanations, the gate value check and the lever registry |

Only records with `model_id == "deterministic"` are consumed. Worker modes (`disabled`, `shadow`,
`active_paper`) are set on the alt-backend side and are paper only.

---
