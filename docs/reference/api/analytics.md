---
title: Analytics API
description: Deterministic math endpoints — no LLM, no database writes, pure computation.
---

# Analytics

Analytics endpoints perform deterministic mathematical computation. They never write to the database and have no LLM dependency. Any strategy or analytics consumer can call them directly.

> [!NOTE]
> All endpoints require `Authorization: Bearer <token>`. Rate-limited to 100 requests/minute per IP.

---

## `POST /v1/analytics/market`

Compute market analytics from return series and optional OHLCV bars. Unlocks FTD and distribution day analysis when bar data is provided.

**Auth required:** Yes

**Request body:**

| Field | Required | Description |
|---|---|---|
| `spy_returns` | Yes | List of SPY daily return floats (e.g. `[0.012, -0.004, 0.019]`). |
| `advance` | No | Advancing issues count (for breadth). |
| `decline` | No | Declining issues count (for breadth). |
| `or_open` | No | Opening range open price (for gap calculation). |
| `prev_close` | No | Previous session close (for gap calculation). |
| `bar_closes` | No | List of OHLCV close prices — enables FTD + distribution day analysis. |
| `bar_highs` | No | Required with `bar_closes` for FTD. |
| `bar_lows` | No | Required with `bar_closes` for FTD. |
| `bar_volumes` | No | Required for distribution day count. |

**Response:** Flat dict of all computed analytics.

```json
{
  "spy_realized_vol_annualized": "0.1876",
  "opening_gap": "0.00288",
  "breadth": {"advance": 1800, "decline": 900, "ratio": "2.0"},
  "follow_through_day": {
    "status": "RALLY_ATTEMPT",
    "rally_day": 3,
    "recent_low_index": 12
  },
  "distribution_day_count": {
    "verdict": "HEALTHY",
    "distribution_days": 1,
    "score": 10
  }
}
```

**Example:**

```bash
curl -X POST http://localhost:8090/v1/analytics/market \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"spy_returns": [0.012, -0.004, 0.019, 0.009, -0.001], "advance": 1800, "decline": 900}'
```

---

## `POST /v1/analytics/ranking`

Rank candidates by weighted score. Returns sorted list with per-feature contributions — useful for understanding why a candidate ranked where it did.

**Auth required:** Yes

**Request body:**

| Field | Required | Description |
|---|---|---|
| `candidates` | Yes | List of dicts, each with a `symbol` key and feature values. |
| `weights` | Yes | Dict mapping feature name → weight (floats, should sum to 1.0). |
| `ascending` | No | List of feature names where lower value is better (e.g. `["spread_pct"]`). |

**Example:**

```bash
curl -X POST http://localhost:8090/v1/analytics/ranking \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "candidates": [
      {"symbol": "NVDA", "relative_volume": 3.5, "atr_pct": 0.04},
      {"symbol": "AAPL", "relative_volume": 1.8, "atr_pct": 0.02}
    ],
    "weights": {"relative_volume": 0.6, "atr_pct": 0.4}
  }'
```

---

## `POST /v1/analytics/portfolio`

Portfolio analytics: gross/net exposure, position weights, sector weights, max concentration, return correlation.

**Auth required:** Yes

**Request body:**

| Field | Required | Description |
|---|---|---|
| `positions` | Yes | List of position dicts. Each must have `symbol`, a price field (`price`, `current_price`, or `avg_cost`), and a quantity field (`quantity` or `qty`). |

**Example:**

```bash
curl -X POST http://localhost:8090/v1/analytics/portfolio \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "positions": [
      {"symbol": "NVDA", "price": "890.00", "quantity": 10},
      {"symbol": "AAPL", "current_price": "195.50", "qty": 25}
    ]
  }'
```

---

## `POST /v1/analytics/execution`

Execution quality analytics: slippage in basis points, fill ratio, order outcome summary, latency histogram.

**Auth required:** Yes

**Request body:**

| Field | Required | Description |
|---|---|---|
| `orders` | Yes | List of order records. Each must have `order_id`, `symbol`, `side`, `intended_price`, `fill_price`, `quantity`. |

---

## `POST /v1/analytics/performance`

Performance analytics from closed trades and optional return series. Passing `returns` unlocks Sortino, Calmar, historical VaR, information ratio, and GARCH volatility forecast.

**Auth required:** Yes

**Request body:**

| Field | Required | Description |
|---|---|---|
| `trades` | Yes | List of closed trades with `gross_pnl` and `costs_known`. |
| `equity_curve` | No | List of equity values for drawdown calculation. |
| `returns` | No | List of daily return floats — unlocks Sortino, Calmar, VaR, IR, GARCH. |
| `risk_free_rate` | No | Annualized risk-free rate as decimal (default `"0"`). |
| `periods_per_year` | No | Trading periods per year (default `252`). |
| `benchmark_returns` | No | Benchmark return series for information ratio. |
| `forecast_horizon` | No | Days ahead for GARCH volatility forecast (1–5). |

**Response (with returns provided):**

```json
{
  "win_rate": "0.6",
  "expectancy_gross": "112.50",
  "max_drawdown": "0.085",
  "sortino_ratio": "2.41",
  "calmar_ratio": "1.87",
  "historical_var_95": "0.021",
  "garch_forecast": {
    "available": true,
    "garch_vol_ann": "0.2841",
    "persistence": "0.9823",
    "converged": true,
    "horizon_days": 5
  }
}
```

---

## `GET /v1/analytics/timeseries`

Historical time series of `typed_output` values for a skill, deduplicated by session date. One data point per session. Use this to build trend charts in a dashboard.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `strategy_id` | string | — | Required. Strategy to query. |
| `skill_name` | string | — | Required. Skill to query (e.g. `market-regime`). |
| `days` | integer | `90` | How many calendar days of history to return. |

**Response:**

```json
{
  "series": [
    {"date": "2024-01-02", "value": "BULLISH", "model_id": "deterministic"},
    {"date": "2024-01-03", "value": "NEUTRAL", "model_id": "publishers/prelude-maas/models/glm-53-flash"},
    {"date": "2024-01-04", "value": "BULLISH", "model_id": "deterministic"}
  ]
}
```

**Example:**

```bash
# 30 sessions of market direction for a chart
curl "http://localhost:8090/v1/analytics/timeseries?strategy_id=ALT-ORB-01&skill_name=market-regime&days=30" \
  -H "Authorization: Bearer $TOKEN"
```

---

## Next steps

- [Dashboard Integration Guide](../../guides/dashboard-integration.md) — using timeseries for live charts
- [Strategy Integration Guide](../../guides/strategy-integration.md) — using performance analytics for attribution
