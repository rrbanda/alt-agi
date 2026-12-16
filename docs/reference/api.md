# API Reference

All endpoints require `Authorization: Bearer <token>` unless noted. Base URL: `http://localhost:8090` (configurable via `ALT_AGI_API_URL`).

Interactive documentation is available at `/docs` (Swagger UI) and `/redoc` (ReDoc) when the service is running.

---

## Health

### `GET /health`

Full health check with database connectivity.

```json
{
  "status": "ok",
  "database": "connected",
  "schema_version": 7,
  "db_engine": "duckdb"
}
```

No auth required.

### `GET /health/trading-ready`

Lightweight liveness probe — no database query. Use this for container health checks in `compose.yaml`.

```json
{"status": "ok"}
```

No auth required.

---

## Intelligence

The core read/write API for typed intelligence records.

### `POST /v1/intelligence`

Publish a new intelligence record. `typed_output` is validated against the declared `typed_output_type` at write time.

**Key body fields:**

| Field | Required | Description |
|---|---|---|
| `intelligence_id` | Yes | Unique record ID. Use deterministic IDs for idempotency. |
| `skill_name` | Yes | Skill that produced this record (e.g., `market-regime`). |
| `typed_output_type` | Yes | One of 16 supported types (see [Typed Outputs](../concepts/typed-outputs.md)). |
| `typed_output` | Conditional | Required when status is COMPLETE. Must conform to `typed_output_type` schema. |
| `strategy_id` | Yes | Strategy scope (e.g., `ALT-ORB-01`). |
| `environment` | Yes | `paper` or `live`. |
| `as_of` | Yes | Timezone-aware ISO 8601 datetime — when the intelligence is valid from. |
| `valid_until` | Yes | Must be after `as_of`. After this time the record is excluded from active queries. |
| `status` | Yes | `COMPLETE`, `PARTIAL`, or `INSUFFICIENT_DATA`. |
| `supersedes_id` | No | ID of the record this supersedes. Used for LLM enhancement over deterministic output. |

**Response:** `201 Created` (new record) or `200 OK` (idempotent — same ID, same content).

### `GET /v1/intelligence`

List active intelligence records for a strategy/environment.

**Key query params:**

| Param | Type | Default | Description |
|---|---|---|---|
| `strategy_id` | str | — | Filter by strategy. |
| `environment` | str | — | `paper` or `live`. Applies source isolation. |
| `skill_name` | str | — | Filter by skill (e.g., `market-regime`). |
| `typed_output_type` | str | — | Filter by output type. |
| `exclude_expired` | bool | `true` | Exclude records past `valid_until`. |
| `exclude_fixtures` | bool | `true` | Exclude `SYNTHETIC_FIXTURE` / `QUARANTINED_FIXTURE`. |
| `updated_since` | datetime | — | Only records with `recorded_at` ≥ this timestamp (incremental sync). |
| `limit` | int | `50` | Max records to return. |

**Response:** Array of intelligence records, most-recent first.

### `GET /v1/intelligence/{intelligence_id}`

Retrieve a single record by ID.

### `GET /v1/intelligence/history`

Full audit trail — includes superseded and expired records.

**Params:** `strategy_id`, `environment`, `skill_name`, `limit` (default 50).

### `GET /v1/intelligence/skill-coverage`

How often each skill has published records for a strategy. Used for dashboard skill health panels.

**Params:** `strategy_id` (required).

**Response:**
```json
{
  "skill_coverage": {
    "market-regime": {"last_published": "2024-01-15T14:30:00Z", "total_records": 42},
    "catalyst-research": {"last_published": "2024-01-15T14:32:00Z", "total_records": 38}
  }
}
```

### `GET /v1/intelligence/generating`

Active LLM generation entries (TTL 120s). Used to show "generating..." state in dashboards.

### `GET /v1/intelligence/export`

Bulk export of intelligence records in NDJSON format for archival or migration.

**Params:** `strategy_id`, `environment`, `skill_name`, `start_date`, `end_date`.

---

## Snapshots

Observation snapshots are the raw input that intelligence records reference.

### `POST /v1/snapshots`

Write a new observation snapshot.

**Key body fields:** `snapshot_id`, `strategy_id`, `snapshot_type`, `source_type`, `quality`, `observed_at`, `available_at`, `payload`.

### `GET /v1/snapshots`

List snapshots. Params: `strategy_id`, `snapshot_type`, `source_type`, `limit`.

### `GET /v1/snapshots/{snapshot_id}`

Get a single snapshot by ID.

---

## Analytics

Deterministic math endpoints — no LLM, no database writes.

### `POST /v1/analytics/market`

Market analytics: realized volatility, relative strength, opening gap, breadth, intraday trend, follow-through days, distribution day count, sector uptrend participation.

**Key body fields:** `spy_returns` (list of floats), `advance` (int), `decline` (int). Optionally `ohlcv_bars` to enable FTD and distribution day analysis.

**Response:** All computed analytics as a flat dict with named keys.

### `POST /v1/analytics/ranking`

Rank candidates by weighted score. Returns sorted list with feature contributions.

**Key body fields:** `candidates` (list of dicts), `weights` (dict of feature→weight), `ascending` (list of features where lower is better).

### `POST /v1/analytics/portfolio`

Portfolio analytics: gross/net exposure, position weights, sector weights, max concentration, return correlation.

**Key body fields:** `positions` (list with `symbol`, `price`/`current_price`/`avg_cost`, `quantity`/`qty`).

### `POST /v1/analytics/execution`

Execution quality analytics: slippage_bps, fill_ratio, order outcome summary, latency histogram.

**Key body fields:** `orders` (list of order records with `order_id`, `symbol`, `side`, `intended_price`, `fill_price`, `quantity`).

### `POST /v1/analytics/performance`

Performance analytics: trade statistics, maximum drawdown, cash-flow-aware return, Sortino ratio, Calmar ratio, historical VaR, information ratio.

Optionally computes GARCH volatility forecast when `returns` list is provided.

**Key body fields:** `trades` (list of closed trades), `returns` (optional list of daily return floats for Sortino/VaR/GARCH).

### `GET /v1/analytics/timeseries`

Historical timeseries of `typed_output` values for a skill, deduplicated by session date. Use for dashboard trend charts.

**Params:** `strategy_id` (required), `skill_name` (required), `days` (default 90).

**Response:** Array of `{session_date, typed_output, model_id, recorded_at}` objects, one per session date.

---

## Risk

Trading halt and position sizing. Strategy engines must check `/v1/risk/status` before entering positions.

### `GET /v1/risk/status`

Returns the current trading halt state. Poll before entering any position.

```json
{
  "trading_allowed": true,
  "halt_reason": null,
  "halted_at": null,
  "reinstated_at": null,
  "set_by": null
}
```

**Fail-safe:** Treat any non-200 response as a halt signal.

**Note:** Halt state is in-memory. A container restart clears the halt and restores `trading_allowed: true`.

### `POST /v1/risk/halt`

Set or clear the trading halt.

```json
// Halt trading
{"halt": true, "reason": "Circuit breaker — VIX spike above 35", "set_by": "admin"}

// Reinstate trading
{"halt": false}
```

### `GET /v1/risk/position-size`

ATR-based Kelly position sizing capped at a maximum equity fraction.

**Query params:**

| Param | Required | Default | Description |
|---|---|---|---|
| `symbol` | Yes | — | Ticker symbol (informational). |
| `account_equity` | Yes | — | Account equity in dollars (e.g., `50000`). |
| `entry_price` | Yes | — | Intended entry price. |
| `stop_loss` | Yes | — | Hard stop price. |
| `risk_pct` | No | `0.01` | Max risk per trade as a decimal fraction (0.01 = 1%). |
| `max_fraction` | No | `0.10` | Max position as fraction of equity (0.10 = 10%). |

**Response:**
```json
{
  "symbol": "NVDA",
  "max_shares": 40,
  "max_notional": "20400.00",
  "stop_distance": "12.50",
  "risk_dollars": "500.00",
  "kelly_fraction": "0.0408",
  "capped": false,
  "methodology_id": "kelly-atr-v1"
}
```

---

## Market Data

Proxied market data with 5-minute caching. Never call these upstream sources directly — use these endpoints.

### `GET /v1/market-data/daily`

Yahoo Finance OHLCV bars for one or more symbols.

**Params:** `symbols` (comma-separated, e.g. `SPY,QQQ,IWM,VIX`), `days` (default 10).

### `GET /v1/market-data/regime-inputs`

Pre-formatted SPY + QQQ + VIX bars for the market-regime skill.

**Params:** `days` (default 10).

### `GET /v1/market-data/sec-filings`

SEC EDGAR filing proxy. Rate-throttled (100ms between requests per SEC policy).

**Params:** `symbol`, `forms` (comma-separated, e.g. `8-K,10-Q`), `max_results` (default 5).

### `GET /v1/market-data/news`

Marketaux financial news proxy. Requires `MARKETAUX_API_TOKEN`.

**Params:** `symbols` (comma-separated), `max_articles` (default 10).

### `GET /v1/market-data/etf-flow`

TickerTrace ETF institutional flow data. No API key required.

**Params:** `symbols` (comma-separated ETF tickers).

### `GET /v1/market-data/gap-scanner`

TradingView gap scanner output — ORB candidate pre-filter.

**Params:** `min_gap_pct` (default 2.0).

### `GET /v1/market-data/sector-uptrend`

Percentage of sectors in confirmed uptrend (Price > SMA50 > SMA200).

---

## Pipeline

Autonomous skill pipeline management.

### `GET /v1/pipeline/status`

Pipeline enabled/running state, recent run results, circuit breaker config.

```json
{
  "enabled": true,
  "running": false,
  "last_run_at": "2024-01-15T14:30:00Z",
  "last_run_status": "success",
  "poll_interval_seconds": 30,
  "max_runtime_seconds": 90
}
```

### `POST /v1/pipeline/trigger`

Manually trigger the skill chain for a specific session date.

**Body:** `{"session_date": "2024-01-15", "strategy_id": "ALT-ORB-01"}`

### `GET /v1/pipeline/runs`

Full run history (last 100 runs, in-memory).

---

## Session

Aggregated session dashboard endpoints.

### `GET /v1/session/today`

Single-call session dashboard — combines skill coverage, pipeline status, and DB stats.

### `GET /v1/session/stream`

Server-sent events (SSE) push stream. Subscribe for real-time intelligence events. See OpenAPI spec at `/docs` for event shapes.

**Headers required:** `Accept: text/event-stream`

### `GET /v1/session/events/stats`

Active SSE subscribers and ring buffer state.

### `GET /v1/session/history`

Intelligence coverage for past N sessions.

**Params:** `strategy_id`, `environment`, `days` (default 30).

### `GET /v1/session/dates`

List of session dates that have intelligence records.

**Params:** `strategy_id`, `environment`.

---

## Experiments

A/B experiment management for strategy research.

### `POST /v1/experiments`

Create an experiment specification.

### `GET /v1/experiments`

List all experiments.

### `GET /v1/experiments/{experiment_id}`

Get a single experiment.

### `POST /v1/experiments/{experiment_id}/results`

Record a result for an experiment (hypothesis, outcome, evidence).

---

## Admin

### `GET /v1/db/stats`

Row counts per table, file size, alert status (whether any table exceeds `DB_ALERT_ROW_THRESHOLD`), and retention config.

### `POST /v1/db/purge`

Purge records older than retention windows. **Always run with `dry_run=true` first.**

**Params:** `dry_run` (bool, default `true`).

```json
{
  "dry_run": true,
  "eligible_intelligence": 142,
  "eligible_snapshots": 89,
  "eligible_fixtures": 12
}
```

### `POST /v1/db/checkpoint`

Flush the DuckDB WAL and write a clean checkpoint. Run before taking a file-level backup.

### `POST /v1/import/backend`

Trigger an import from the alt-backend intelligence-export API. Requires `BACKEND_BASE_URL` to be configured. Only accepts data from `is_production_deployment: true` backends.

### `POST /v1/quarantine/snapshots/{snapshot_id}`

Move a snapshot to `QUARANTINED_FIXTURE` status. Preserves the record for audit but excludes it from all retrieval.

### `GET /v1/quarantine/log`

List all quarantined records.

---

## Observability

### `GET /metrics`

Prometheus metrics endpoint. Scrape with `Authorization: Bearer <token>`. See [Monitoring guide](../deployment/monitoring.md).

---

## Skills

### `GET /v1/skills`

List all registered skill definitions (repository metadata).

### `GET /v1/skills/{name}`

Get a single skill definition by name.
