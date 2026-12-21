# Integrations: who calls alt-agi, and what alt-agi runs by itself

Verified against the code of alt-agi, alt-backend and alt-ui on 2026-12-19. Every
`METHOD /path` row in the tables below is checked by `tests/contract/test_integrations_doc.py`
to exist in alt-agi's API, so a renamed or removed endpoint fails CI. Scopes and role
confinement for each endpoint are listed in AGENTS.md (API table, security model).

## 1. What alt-agi runs by itself

One asyncio scheduler inside the alt-agi process (`alt_agi/scheduler/jobs.py`):

| Job | When (ET) | What it does |
|---|---|---|
| `pipeline.poll` | every `PIPELINE_POLL_INTERVAL_SECONDS` (30 s) on NYSE trading days, when `PIPELINE_ENABLED` | the deterministic pipeline: premarket scan, regime, event calendar, eligibility (08:00–09:28), CANDIDATES import + ranking chain (09:35–10:00), intraday halt re-checks every 5 min until the close. Publishes through alt-agi's own intelligence API as the `pipeline` principal |
| `ops.freshness_monitor` | every 60 s | expected-record freshness gauges, stale ops-alert sweep |
| `backup` | `BACKUP_SCHEDULE_TIME_ET` (16:30), trading days | CHECKPOINT + `EXPORT DATABASE` to `BACKUP_DIR` |
| `purge` | `PURGE_SCHEDULE_TIME_ET` (16:45), only after today's backup | retention purge (`protect_actual`) |
| `agent.post_close_import` | close + 10 min (16:10; 13:10 early close), retries to close + 45 min | imports EXECUTIONS / PERFORMANCE / DECISION snapshots from alt-backend's export API |
| `agent.gateway_probe` | every `AGENT_POLL_INTERVAL_SECONDS` (60 s) | cached `GET {AGENT_URL}/v1/models` |
| `agent.metrics` | with the agent group | findings / value / escalation gauges, and scheduled-run missing / failed for both `AGENT_SCHEDULE` slots and expected Hermes-cron runs |
| `agent.schedule` | with the agent group | starts `AGENT_SCHEDULE` slots. **Empty in production**: Hermes cron owns the agent schedule |
| `experiments.claim_expiry` | with the agent group | expires stale runner claims (24 h) |

**Agent schedule (Hermes cron, not alt-agi).** `agent-profiles/hermes/altagi/cron-jobs.yaml`,
applied to Hermes by `python -m alt_agi hermes-cron-sync`. Weekdays: premarket-check 08:50
(public profile), session-debrief 16:20, regime-review 16:36 (public), catalyst-review 16:52
(public), pipeline-audit 17:08, strategy-optimization 17:24; weekly-review Fridays 17:45;
alert-investigation fired per forwarded domain alert. Each job calls alt-agi only through
`/mcp` (`begin_run` first, `end_run` last). With `hermes-cron-sync --roles` (the agent office,
`docs/concepts/agent-office.md`) the same jobs run in their role's profile and post to its
channel, and the pot review becomes one job (plus a retry job) per advisory pot posted to the
pot's channel.

**Engineer (Pi coding agent).** Its own image (`ghcr.io/rrbanda/alt-agi-engineer`) with a
baked-in schedule (`engineer/schedule.toml`): fix-pr weekdays 18:30, skill-graduation
Saturdays 10:00. It never calls alt-agi; it talks only to GitHub (rrbanda/alt-agi).

### Outbound calls alt-agi makes

| To | Calls | Why |
|---|---|---|
| alt-backend reader (export API, `BACKEND_BASE_URL`) | `GET /api/v1/intelligence-export/{capabilities,sessions/current,snapshots,executions,performance,decisions}` | CANDIDATES auto-import, post-close import (provenance-verified) |
| Hermes (`AGENT_URL`) | `GET /v1/models`, `POST /v1/runs` + `GET /v1/runs/{id}/events`, `GET /v1/runs/{id}`, `POST /v1/runs/{id}/stop` | gateway probe; on-demand / copilot / eval runs |
| Hermes webhook (`AGENT_WEBHOOK_URL`) | `POST /webhooks/altagi-alert` (HMAC V2) | newly firing **team=domain** alerts → alert-investigation |
| Public data providers | Yahoo Finance, SEC EDGAR, Nasdaq, Fed/BLS/BEA/Census, TradingView screener, TickerTrace, Marketaux (optional), Polymarket (log only) | `/v1/market-data/*` and the pipeline |

## 2. alt-backend → alt-agi

### Paper worker (`orb-worker`, alt-backend `app/`)

Every read fails open: unavailable or malformed → trade the baseline.

| Method | Path | Caller | Purpose |
|---|---|---|---|
| GET | `/v1/premarket-scan` | `orb_universe.py`, `orb_session.py` | universe (re-fetched at the 09:25 freeze) |
| GET | `/v1/market-data/gap-scanner` | `orb_universe.py` | universe fallback (tier 2) |
| GET | `/v1/intelligence` | `services/intelligence_consumer.py` | CandidateRanking (tiers), MarketRegimeAssessment, EligibilityAssessment |
| GET | `/v1/market-data/eligibility` | `orb_event_risk_log.py`, consumer | per-symbol eligibility (hard exclusions when enabled) |
| GET | `/v1/market-data/event-calendar` | `orb_event_risk_log.py`, consumer | event risk (log only) |
| GET | `/v1/market-data/catalyst-vetoes` | consumer | intraday SEC-filing vetoes |
| POST | `/v1/snapshots` | `orb_eod.py` | TRADE_OUTCOME after the close (409 = already published) |
| POST | `/v1/ops/alerts/worker` | worker alerting | critical worker events (`orb-worker` principal) |

The worker does **not** read alt-agi's `/v1/risk/*` kill switch: it has its own kill switch
(`read_kill_switch` in alt-backend). alt-agi's kill switch currently has no consumer.

### Experiment runner and promoter (host jobs, alt-backend `backtest/`)

| Method | Path | Caller |
|---|---|---|
| PUT | `/v1/experiments/catalog` | runner |
| POST | `/v1/experiments/claim` | runner |
| POST | `/v1/experiments/{experiment_id}/runner-result` | runner |
| POST | `/v1/experiments/{experiment_id}/runner-failure` | runner |
| POST | `/v1/analytics/levers/skip-replays` | runner |
| GET | `/v1/experiments/promotions` | promoter |
| GET | `/v1/experiments/reversals` | promoter |
| POST | `/v1/experiments/{experiment_id}/promotion-pr` | promoter |
| POST | `/v1/experiments/{experiment_id}/promotion-status` | promoter |
| POST | `/v1/experiments/{experiment_id}/reversal-pr` | promoter |
| POST | `/v1/experiments/{experiment_id}/reversal-status` | promoter |
| GET | `/v1/analytics/levers` | promoter / nightly lever guard |
| POST | `/v1/ops/alerts/worker` | promoter (failure alerts) |

## 3. alt-ui → alt-agi

alt-ui reads most of its data from alt-backend's reader (`/api/v1/intelligence-export/*`,
`/api/v1/live/*`). From alt-agi it calls:

| Method | Path | Caller (alt-ui `src/`) | Purpose |
|---|---|---|---|
| GET | `/v1/session/today` | `lib/api/session-day.ts` | session dashboard |
| GET | `/v1/session/history` | `lib/api/session-day.ts` | past sessions |
| GET | `/v1/session/stream` | `lib/api/hooks/use-pipeline-stream.ts` | live SSE updates |
| GET | `/v1/pipeline/status` | `lib/api/session-day.ts` | pipeline state |
| POST | `/v1/pipeline/trigger` | `lib/api/session-day.ts` (`triggerPipeline`) | manual pipeline run. **Admin scope in alt-agi**: alt-ui's read-scoped token gets 403, so this button cannot work as deployed |

## 4. Other callers

| Method | Path | Caller |
|---|---|---|
| POST | `/mcp` | Hermes (profiles `altagi` / `altagi-public`, and the office role profiles `chief` / `pm` / `analyst` / `coach` / `product`): the only way agents reach alt-agi; alt-infra's HolmesGPT (`get_ops_status`, `get_briefing` as sre only; spec 0009) |
| GET | `/v1/profiles/reviews` | `hermes-cron-sync --roles` (token `ALT_AGI_CRON_SYNC_TOKEN`, a read principal with **no environments restriction** — a restricted one silently sees fewer pots): the advisory pots, to generate each pot's job and retry job |
| POST | `/v1/ops/alerts/webhook` | Alertmanager (`monitoring` principal) |
| GET | `/metrics` | Prometheus (`monitoring` principal) |
| POST | `/v1/ops/alerts/worker` | db-maintenance (backup / retention failures, labelled `team=infra`) |
| GET | `/v1/agent/findings/escalations` | issue filer (host job) |
| POST | `/v1/agent/findings/{finding_id}/issue-filed` | issue filer |
| POST | `/v1/agent/findings/{finding_id}/issue-state` | issue filer |
| GET | `/v1/product/signals` | product discovery (owner UI; the later product-discovery skill) |
| GET | `/v1/product/proposals` | the owner's proposal cards |
| POST | `/v1/product/proposals/{proposal_id}/decision` | the owner (UI principal or admin): approve / park / reject |
| POST | `/v1/product/proposals/{proposal_id}/release` | the owner: the approved proposal shipped |
| GET | `/health` | liveness probes (unauthenticated) |
