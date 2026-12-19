---
title: Architecture
description: How the two-tier intelligence model works, the trading day timeline, and the key constraints every operator should know.
---

# Architecture

alt-agi is a REST service that sits alongside your trading strategy and answers questions about the market before you need to act on them. It never submits orders, never reads broker credentials, and has no opinion about what trades you take. Its job is to answer one question well: *what does the market look like right now, and how should it change what I do?*

---

## The trading day timeline

The sequence below shows a typical ORB session. The numbers are illustrative — the actual timing depends on your pipeline configuration and LLM provider.

```
8:55 AM   Pipeline fires (pre-open trigger)
          Market data fetched: SPY/QQQ/VIX bars, breadth, SEC filings, news

9:20 AM   Tier 1 — Deterministic pipeline completes (~25s total)
          ┌─ MarketRegimeAssessment published
          │  direction: BULLISH, structure: TRENDING, volatility: NORMAL
          │  tail_scenarios: [{VIX>25 spike, 12% probability}]
          │
          ├─ CatalystAssessment published
          │  NVDA: CONFIRMED (8-K earnings release, keyword matched)
          │  AMD:  UNVERIFIED (sector news, low keyword signal)
          │
          └─ CandidateRanking published
             NVDA #1 — predicted +1.8%, risk 0.8%
             AMD  #2 — predicted +1.2%, risk 1.6%

9:28 AM   Your strategy calls GET /v1/intelligence
          Reads Tier 1 intelligence. Gate opens. Execution begins.

4:15 PM   Agent tier (advisory, off the order path) — post-close debrief
          alt-agi starts the session-debrief skill on the agent gateway; the agent
          reads the day's deterministic records and outcomes through alt-agi's MCP
          tools and publishes an AdvisoryAnalysis + experiment proposals
```

The deterministic records are the decision of record. The agent never runs between the
open and the close for the decision chain, and its output never supersedes them.

---

## Components

```mermaid
graph TB
    SE["Strategy Engine\n(ORB worker / any algo)"]
    AGI["alt-agi :8090"]
    DET["Tier 1 — Deterministic Pipeline\nmarket-regime · catalyst-research\nopportunity-ranking\n~25s, always fires"]
    LLM["Agent tier (advisory)\nHermes API server\npost-close debrief · on demand"]
    DB[("DuckDB\nintelligence · snapshots\nexperiments · quarantine")]
    MD["Market Data Proxies\nYahoo Finance · SEC EDGAR\nMarketaux / Yahoo RSS · TickerTrace"]

    SE -->|"POST /v1/snapshots"| AGI
    AGI -->|"GET /v1/intelligence"| SE
    AGI --> DET
    DET --> DB
    AGI -->|"POST /v1/runs"| LLM
    LLM -->|"MCP tools /mcp\n(advisory records)"| AGI
    MD -->|"cached 5 min"| AGI
```

**Strategy engine** — your trading code. It publishes observation snapshots (candidates, executions, performance) and reads intelligence records before gate decisions. It never waits in the hot path; intelligence is pre-computed and cached in DuckDB.

**alt-agi service** — runs analytics, stores evidence, validates typed outputs at write time, and enforces source isolation rules at read time. No broker client, no order submission, no account balance management.

**Deterministic pipeline** — three skills run in sequence using only math and public data. No LLM required. Always fires when `PIPELINE_ENABLED=true`.

**Agent tier** — off the order path. Runs the post-close debrief and on-demand research / performance / execution / portfolio analysis. It reaches alt-agi only through typed MCP tools with its own write-scoped token; every record it writes carries the alt-agi run id (`producer_run_id`) and is advisory (`AdvisoryAnalysis`, experiments). It never supersedes deterministic records.

**DuckDB** — embedded analytics database. Runs inside the FastAPI process on a named Podman volume. The strategy engine reads from it via the REST API; nothing talks to DuckDB directly.

---

## Who produces what

| Producer | When | Output |
|---|---|---|
| Deterministic pipeline (`market-regime`, `premarket-scan`, `event-calendar`, `eligibility`, `catalyst-research`, `opportunity-ranking`) | Pre-open (08:00–09:28 ET), at the 09:35 freeze, 5-min intraday halt re-check | `MarketRegimeAssessment`, `PremktScanResult`, `EventCalendar`, `EligibilityAssessment`, `CatalystAssessment`, `CandidateRanking` — the decision of record |
| Agent `session-debrief` | 16:15 ET (default `ALT_AGI_AGENT_SCHEDULE`, trading days) | `AdvisoryAnalysis` (SESSION_DEBRIEF) |
| Agent `regime-review`, `catalyst-review` | 16:20 / 16:25 ET (schedule) or on demand | `AdvisoryAnalysis` reviewing the deterministic records |
| Agent `pipeline-audit` | 16:30 ET (schedule) | `AdvisoryAnalysis` PIPELINE_AUDIT: checks + typed defects (severity, record ids, expected vs observed) |
| Agent `strategy-optimization` | 16:40 ET (schedule) or on demand | `AdvisoryAnalysis` STRATEGY_PROPOSAL + at most one runnable experiment variant ([Experiment loop](experiment-loop.md)) |
| Agent `performance-evaluation`, `execution-analysis`, `portfolio-analysis` | On demand | `AdvisoryAnalysis` / `ExecutionAnalysis` |
| Agent `quantitative-research` | On demand | `AdvisoryAnalysis` RESEARCH |

---

## Supersession

Records are immutable; a producer revises its own record by publishing a new id with
`supersedes_id`. A producer may only supersede its own records (admin excepted), and
agent principals cannot publish operational typed outputs at all, so an agent can never
hide the deterministic decision of record. Production queries should pass
`exclude_superseded=true`.

---

## Why DuckDB?

DuckDB is embedded. No separate database server, no connection pooling, no network hop between the API and storage. The database file lives on a Podman volume; a fresh deployment mounts the same volume and all historical intelligence is immediately available.

It is analytical. Intelligence aggregation queries — `GROUP BY session_date`, window functions over skill history, time-series rollups — execute efficiently on DuckDB's columnar engine without any index tuning.

It is simple to operate. `POST /v1/db/checkpoint` flushes the WAL and writes a clean checkpoint. `GET /v1/db/stats` shows row counts and file size. No replication, no WAL archiving, no vacuuming.

The tradeoff is **single-writer**. DuckDB file locking prevents more than one OS process from opening the same file.

> [!CAUTION]
> Never run more than one uvicorn worker against the same DuckDB file. `--workers 2` will fail — the second worker crashes with a DuckDB IOException on startup. Never mount the same volume on two containers simultaneously. Scale vertically, not horizontally.

---

## Source isolation

Intelligence is tagged at write time with `source_type` and `environment`. The database enforces these isolation rules at every read:

| Source type | Readable from |
|---|---|
| `LIVE_ACTUAL` | Only when querying with `environment=live` |
| `PAPER_ACTUAL` | Only when querying with `environment=paper` |
| `PUBLIC_OBSERVATION` | Any environment — market regime and catalysts are shared |
| `SYNTHETIC_FIXTURE` | Only with `exclude_fixtures=false` (dev/audit only) |

A paper strategy cannot accidentally consume live intelligence. A live strategy cannot accidentally consume fixture data. The isolation is enforced in SQL, not in application logic.

---

## What alt-agi never does

- Submits orders or cancellations to any broker
- Reads broker API credentials or account tokens
- Modifies your strategy's position sizing logic directly
- Calls Yahoo Finance, SEC EDGAR, or Marketaux outside its own proxies
- Shares `LIVE_ACTUAL` intelligence with a `paper` environment query
- Silently overwrites an intelligence record — same ID + different content = HTTP 409

---

## Next steps

- [Intelligence Lifecycle](intelligence-lifecycle.md) — how records move from PUBLISHED to SUPERSEDED to EXPIRED to PURGED
- [Source Isolation](source-isolation.md) — why LIVE_ACTUAL and PAPER_ACTUAL intelligence never mix
- [Pipeline Setup](../guides/pipeline-setup.md) — enable the autonomous pipeline and add LLM enhancement
