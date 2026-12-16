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

9:40 AM   Tier 2 — Agent-enhanced intelligence arrives
          LLM reads full 8-K text, verifies earnings numbers, updates catalyst confidence
          New MarketRegimeAssessment published with supersedes_id → Tier 1 record
          Next gate decision uses the richer Tier 2 view

4:30 PM   TRADE_OUTCOME snapshot published by backend
          session-debrief skill compares predictions vs. actuals
          ranking_weight_patches generated for tomorrow's session
```

The strategy never waits for Tier 2. If the LLM is unavailable, slow, or returns below-confidence output, Tier 1 intelligence is already there. The gate never blocks.

---

## Components

```mermaid
graph TB
    SE["Strategy Engine\n(ORB worker / any algo)"]
    AGI["alt-agi :8090"]
    DET["Tier 1 — Deterministic Pipeline\nmarket-regime · catalyst-research\nopportunity-ranking\n~25s, always fires"]
    LLM["Tier 2 — Agent Tier\nany OpenAI-compatible gateway\nasync, supersedes Tier 1"]
    DB[("DuckDB\nintelligence · snapshots\nexperiments · quarantine")]
    MD["Market Data Proxies\nYahoo Finance · SEC EDGAR\nMarketaux · TickerTrace"]

    SE -->|"POST /v1/snapshots"| AGI
    AGI -->|"GET /v1/intelligence"| SE
    AGI --> DET
    DET -->|"supersedes_id →"| LLM
    DET --> DB
    LLM --> DB
    MD -->|"cached 5 min"| AGI
```

**Strategy engine** — your trading code. It publishes observation snapshots (candidates, executions, performance) and reads intelligence records before gate decisions. It never waits in the hot path; intelligence is pre-computed and cached in DuckDB.

**alt-agi service** — runs analytics, stores evidence, validates typed outputs at write time, and enforces source isolation rules at read time. No broker client, no order submission, no account balance management.

**Deterministic pipeline** — three skills run in sequence using only math and public data. No LLM required. Always fires when `PIPELINE_ENABLED=true`.

**Agent tier** — fires asynchronously after Tier 1. Reads filings in full text, reasons over news, and produces higher-quality intelligence. Its output supersedes the deterministic record via `supersedes_id`. The strategy engine reads whichever non-superseded, non-expired record exists when it queries — usually Tier 2 by the time the opening bell rings.

**DuckDB** — embedded analytics database. Runs inside the FastAPI process on a named Podman volume. The strategy engine reads from it via the REST API; nothing talks to DuckDB directly.

---

## Skill coverage by tier

| Skill | Tier 1 (deterministic) | Tier 2 (agent) | Typed output |
|---|---|---|---|
| `market-regime` | Full — math + breadth indicators | Enhances with narrative context | `MarketRegimeAssessment` |
| `catalyst-research` | Keyword classification only | Reads full filing/news text | `CatalystAssessment` |
| `opportunity-ranking` | Full — ATR, RVOL, regime fit | Enhances with qualitative factors | `CandidateRanking` |
| `portfolio-analysis` | No output | Required | `PortfolioContext` |
| `execution-analysis` | No output | Required | `ExecutionProfileRecommendation` |
| `performance-evaluation` | Math only (Sortino, VaR, GARCH) | Interprets patterns, identifies regime | `PerformanceEvaluation` |
| `strategy-optimization` | No output | Required | `ExperimentSpecification` |
| `quantitative-research` | No output | Required | `ExperimentResult` |

`PIPELINE_ENABLED=true` runs the deterministic tier. Setting `AGENT_URL` enables the agent tier for all 8 skills. For the core ORB use case — market regime + catalyst + ranking — the deterministic tier alone is a functional baseline.

---

## The superseding model

When an agent-enhanced record supersedes a deterministic record, both records remain in the database. The deterministic record is not deleted — it becomes the evidence baseline for the agent record.

```
GET /v1/intelligence?exclude_superseded=true
→ Returns the agent-enhanced record (if available), or the deterministic record if not

GET /v1/intelligence/history
→ Returns both records; superseded record shows superseded_by field
```

Your backend should always pass `exclude_superseded=true` in production queries. This ensures it reads the best available intelligence without needing to know whether Tier 2 has fired.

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
