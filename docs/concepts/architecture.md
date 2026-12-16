---
title: Architecture
description: How the two-tier intelligence model works, why DuckDB is embedded, and the single-writer constraint.
---

# Architecture

alt-agi is a FastAPI REST service that provides typed, evidence-backed intelligence to any algorithmic trading strategy. It never submits orders, never reads broker credentials, and has no opinion about what trades you take. Its job is to answer one question well: *what does the market look like right now, for this strategy, in this environment?*

## Components

```
┌─────────────────────────────────────────────────────────────────┐
│                        Strategy Engine                          │
│         (ORB worker, any algo, your custom engine)              │
└───────────────────────┬──────────────────────▲──────────────────┘
                        │ POST /v1/snapshots    │ GET /v1/intelligence
                        ▼                       │
┌─────────────────────────────────────────────────────────────────┐
│                   alt-agi  :8090                                │
│                                                                 │
│  ┌──────────────────┐    ┌──────────────────────────────────┐   │
│  │  Deterministic   │    │         Hermes (optional)        │   │
│  │  Pipeline        │    │  nousresearch/hermes-agent:stable│   │
│  │  Tier 1 ~25s     │───▶│  Tier 2 — supersedes Tier 1     │   │
│  │  always fires    │    │  fires async, best-effort        │   │
│  └────────┬─────────┘    └──────────────┬───────────────────┘   │
│           │                             │                        │
│           ▼                             ▼                        │
│  ┌─────────────────────────────────────────────────────────┐    │
│  │                DuckDB (embedded)                        │    │
│  │   intelligence | snapshots | experiments | quarantine   │    │
│  └─────────────────────────────────────────────────────────┘    │
│                                                                 │
│  ┌────────────────────────────────────────────────────────┐     │
│  │  Market data proxies (cached 5 min)                    │     │
│  │  Yahoo Finance · SEC EDGAR · Marketaux · TickerTrace   │     │
│  └────────────────────────────────────────────────────────┘     │
└─────────────────────────────────────────────────────────────────┘
```

**Strategy engine** — your trading code. It publishes observation snapshots to alt-agi, then reads intelligence records to adjust its decisions. It never waits in the hot path; intelligence is pre-computed and cached in DuckDB.

**alt-agi service** — the brain. It runs analytics, stores evidence, validates typed outputs at write time, and enforces source isolation rules at read time. It has no broker client, no order submission, no account balance management.

**Deterministic pipeline** — three skills (market-regime, catalyst-research, opportunity-ranking) run in sequence using only math and public data. No LLM required. Completes in roughly 25 seconds. Always fires when `PIPELINE_ENABLED=true`.

**Hermes agent** — an optional LLM tier. When configured, it runs the same three skills using natural language reasoning over the same market data, producing richer evidence. Its output is published as a new intelligence record that *supersedes* the deterministic one. The strategy engine never waits for Hermes; it reads whatever the latest non-expired record is.

**DuckDB** — embedded analytics database. Runs inside the FastAPI process on a named Podman volume. The strategy engine reads from it via the REST API; nothing talks to DuckDB directly.

## Why DuckDB?

DuckDB fits this use case better than PostgreSQL for three reasons.

First, it's embedded. No separate database server to run, no connection pooling to configure, no network hop between the API and storage. The database file lives on a Podman volume; a fresh deployment mounts the same volume and all historical intelligence is immediately available.

Second, it's analytical. Intelligence aggregation queries — `GROUP BY session_date`, window functions over skill history, time-series rollups — execute efficiently on DuckDB's columnar engine without any index tuning.

Third, it's simple to operate. `POST /v1/db/checkpoint` flushes the WAL and writes a clean checkpoint. `GET /v1/db/stats` shows row counts and file size. No replication, no WAL archiving, no vacuuming.

The tradeoff is **single-writer**. DuckDB file locking prevents more than one OS process from opening the same file. Within the process, a `ThreadPoolExecutor(max_workers=1)` serializes all database operations. This means:

> [!CAUTION]
> Never run more than one uvicorn worker against the same DuckDB file. `--workers 2` will fail — the second worker crashes with a DuckDB IOException on startup. Never mount the same volume on two containers simultaneously. Horizontal scaling is not supported; scale vertically or partition by strategy.

## The two-tier guarantee

The strategy gate — the moment your trading code decides whether to act — must never block waiting for an LLM.

Tier 1 (deterministic) is the guarantee. It runs on a fixed schedule, uses only math and cached public data, and produces a typed `MarketRegimeAssessment`, `CatalystAssessment`, and `CandidateRanking` in roughly 25 seconds. If Hermes is unavailable, misconfigured, or slow, Tier 1 intelligence is still there.

Tier 2 (Hermes) is a best-effort enhancement. It fires asynchronously after Tier 1 completes. If it succeeds, it publishes a new intelligence record with `supersedes_id` pointing to the Tier 1 record. The strategy engine reads whichever non-superseded, non-expired record exists when it queries — usually Tier 2 by the time the trading session opens, but Tier 1 if Hermes hasn't finished yet.

```
09:00  Pipeline poll fires
09:00  Tier 1 runs (deterministic)         ← intelligence available
09:25  Tier 1 publishes MarketRegimeAssessment[model_id=deterministic]
09:25  Hermes enhancement triggered async
09:28  Strategy engine reads intelligence  ← might be Tier 1 or Tier 2
09:35  Hermes publishes MarketRegimeAssessment[model_id=hermes]  ← supersedes Tier 1
09:40  Strategy engine reads intelligence  ← Tier 2 (Hermes)
```

## Threat model — what alt-agi never does

- Never submits orders or cancellations to any broker
- Never reads broker API credentials or account tokens
- Never modifies your strategy's position sizing logic
- Never calls yfinance, SEC EDGAR, or Marketaux directly from outside its own proxies
- Never shares `LIVE_ACTUAL` intelligence with a `paper` environment query (source isolation enforced in DB)
- Never silently overwrites an intelligence record — same ID + different content = HTTP 409

---

## Next steps

- [Intelligence Lifecycle](intelligence-lifecycle.md) — how records move from PUBLISHED to EXPIRED to SUPERSEDED to PURGED
- [Source Isolation](source-isolation.md) — why LIVE_ACTUAL and PAPER_ACTUAL intelligence never mix
- [Pipeline Setup](../guides/pipeline-setup.md) — enable the autonomous pipeline and add LLM enhancement
