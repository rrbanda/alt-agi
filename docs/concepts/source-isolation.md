---
title: Source Isolation
description: How LIVE_ACTUAL, PAPER_ACTUAL, and PUBLIC_OBSERVATION source types are isolated at retrieval time.
---

# Source Isolation

Every piece of data in alt-agi — snapshots, intelligence records, evidence entries — carries a `source_type` label. This isn't metadata for display. It's an enforcement boundary: the database query layer uses it to prevent intelligence from one environment from contaminating another.

## The seven source types

### LIVE_ACTUAL

Real money. Real broker. This source type is attached to observations from a live trading account: fills, positions, realized P&L, account equity. Intelligence derived from `LIVE_ACTUAL` observations is scoped exclusively to live environment queries. A paper strategy cannot accidentally consume live intelligence.

If you're running a paper strategy alongside a live strategy on the same alt-agi instance, the two environments never see each other's account-specific intelligence.

### PAPER_ACTUAL

A real Alpaca Paper account with real API calls, but simulated capital. This is the standard source type for development and validation of new strategies. Intelligence from `PAPER_ACTUAL` observations is only returned when querying with `environment=paper`.

### PUBLIC_OBSERVATION

Market data with no account scope: SPY/QQQ/IWM prices from Yahoo Finance, SEC filings from EDGAR, news from Marketaux, sector breadth from TradingView. This source type is **shared across all environments**. A `MarketRegimeAssessment` published under `environment=paper` using `PUBLIC_OBSERVATION` data is visible to `environment=live` queries.

This is the right behavior. Market regime doesn't depend on which account you're trading. You shouldn't have to run the market-regime skill separately for paper and live.

### HISTORICAL_REPLAY

Backtest data replayed from alt-backend's `orb_replay.py`. Used for strategy validation, not for operational decisions. Excluded from operational retrieval by default; pass `exclude_fixtures=false` to access it.

### SHADOW_SIMULATION

Hypothetical allocation calculations — what the strategy *would have* done under different parameters. Never operational. Use for counterfactual analysis and experiment design.

### SYNTHETIC_FIXTURE

Test data written by integration tests or development scripts. Always excluded from every operational query. Even `GET /v1/intelligence?strategy_id=...` without any fixture filter will never return `SYNTHETIC_FIXTURE` records.

> [!NOTE]
> `SYNTHETIC_FIXTURE` is a one-way label. Once written, it only appears when explicitly passing `exclude_fixtures=false` on an admin call. Never use it for data you intend to retrieve in normal operation.

### QUARANTINED_FIXTURE

Records that were mislabeled or corrupted and moved to quarantine via `POST /v1/quarantine/snapshots/{id}`. Preserved for audit and investigation, but excluded from all retrieval — even with `exclude_fixtures=false`. The quarantine log is accessible at `GET /v1/quarantine/log`.

## Retrieval isolation rules

The isolation rules are enforced by `IntelligenceRepo.list()` in the database layer, not by the API caller. Even if a caller omits the `environment` parameter, the database applies the correct filter.

| Source type | `environment=live` query sees it? | `environment=paper` query sees it? | `environment=test` query sees it? |
|---|---|---|---|
| `LIVE_ACTUAL` | Yes | No | No |
| `PAPER_ACTUAL` | No | Yes | No |
| `PUBLIC_OBSERVATION` | Yes | Yes | Yes |
| `HISTORICAL_REPLAY` | No (excluded) | No (excluded) | No (excluded) |
| `SHADOW_SIMULATION` | No (excluded) | No (excluded) | No (excluded) |
| `SYNTHETIC_FIXTURE` | No (excluded) | No (excluded) | No (excluded) |
| `QUARANTINED_FIXTURE` | No (excluded) | No (excluded) | No (excluded) |

"Excluded" means excluded by the default `exclude_fixtures=true` filter. Pass `exclude_fixtures=false` to retrieve `HISTORICAL_REPLAY` and `SHADOW_SIMULATION` for research. `SYNTHETIC_FIXTURE` and `QUARANTINED_FIXTURE` are excluded even with `exclude_fixtures=false`.

## Why this matters

> [!WARNING]
> Never publish `LIVE_ACTUAL` observations with `environment=paper` or vice versa. Source isolation is enforced at the DB query layer, but only if `source_type` is set correctly at write time. Mislabeled data bypasses the isolation boundary and can contaminate environment-specific intelligence.

Without source isolation, a paper trading strategy running on the same instance as a live strategy could read live-account intelligence and make decisions based on live execution fills. That's a data contamination problem: paper results would no longer reflect a realistic paper-only scenario.

Conversely, a live strategy should never make decisions based on intelligence derived from paper simulations — the fill quality, slippage, and account constraints are different.

The enforcement is at the database query level, not the API level, because API-level enforcement is easy to bypass with the wrong query parameter. The database enforces the boundary regardless of what the caller sends.

## Practical guidelines

**Deterministic pipeline** — the pipeline publishes market-regime and catalyst intelligence as `PUBLIC_OBSERVATION`, making it available to all environments from a single pipeline run. It publishes candidate-ranking intelligence as `PAPER_ACTUAL` or `LIVE_ACTUAL` depending on `ENVIRONMENT` config.

**Import from alt-backend** — `POST /v1/import/backend` imports snapshots with the source type they were written with in alt-backend. The import endpoint rejects sources with `is_production_deployment: false` to prevent test database data from contaminating production.

**Tests** — always use `SourceType.SYNTHETIC_FIXTURE` in test fixtures. The test environment sets `exclude_fixtures=false` explicitly in fixture helpers. Never use `PAPER_ACTUAL` or `LIVE_ACTUAL` source types in test data.

**Research** — use `HISTORICAL_REPLAY` for backtest replay data and `SHADOW_SIMULATION` for hypothetical calculations. Query with `exclude_fixtures=false` to access them. Never promote this data to `PUBLIC_OBSERVATION` — the isolation labels are permanent.

---

## Next steps

- [Typed Outputs](typed-outputs.md) — the 16 typed output schemas intelligence records carry
- [Intelligence Lifecycle](intelligence-lifecycle.md) — how records are written, superseded, and purged
- [Strategy Integration](../guides/strategy-integration.md) — how to query intelligence with the correct environment scope
