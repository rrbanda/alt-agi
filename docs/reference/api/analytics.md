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
    {"date": "2024-01-03", "value": "NEUTRAL", "model_id": "<your-model-id>"},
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

## `GET /v1/analytics/intelligence-gate`

**Does the AI intelligence gate improve results versus trading without it?** Deterministic (no LLM),
read scope. Also exposed as the read-only MCP tool `get_intelligence_gate_value`.

**Query parameters:**

| Parameter | Default | Description |
|---|---|---|
| `environment` | `paper` | `paper` / `live` / `public`. Enforced against the token's `environments` (the default too); `public` sees no account-scoped trades. |
| `strategy_id` | `ALT-ORB-01` | |
| `start`, `end` | all sessions | Inclusive session dates. |
| `min_sessions`, `min_gated_trades` | `20`, `30` | COLLECTING thresholds. |
| `allow_rule_derived` | `false` | Use the published ×0.5 rule for doubtful trades with no recorded counterfactual (flagged `rule_derived`). |
| `doubtful_sizing_applied` | `false` | The worker's `ALT_AGI_DOUBTFUL_SIZING_ENABLED` for decisions that do not say (false = observe-only: traded size is the no-gate size). |

**Inputs** (stored in alt-agi): TRADE_OUTCOME snapshots (realized trades), DECISION snapshots (the worker's
decision attribution: tier, `baseline_quantity`, `shadow_quantity` = `doubtful_counterfactual_qty`,
`actual_quantity`; imported best-effort by the post-close import) and alt-agi's deterministic
CandidateRanking (tier only, when no DECISION record — a fallback that can disagree with what the worker
recorded).

**Definitions.** The gate only changes the size of `doubtful` symbols. For a doubtful trade,
`g = shadow_quantity / baseline_quantity`; observe-only: `qty_without_gate` = traded qty,
`qty_with_gate = floor(qty × g)`; applied: `qty_with_gate` = traded qty, `qty_without_gate = floor(qty / g)`.
`pnl_* = (gross_pnl / qty) × qty_*`; `gate_effect = pnl_with_gate − pnl_without_gate` (positive = the gate
helped). A session is *complete* when every trade is evaluable; only complete sessions enter the verdict.

**Verdict:** `COLLECTING` (fewer complete sessions or gated trades than the thresholds), `HELPS` / `HURTS`
(the 95% percentile-bootstrap CI of the mean session effect — 5000 resamples, fixed seed — is entirely
above / below 0), otherwise `NO_DETECTABLE_EFFECT`.

**Caveats** (also in the response): the counterfactual assumes identical fills; gate-rejected symbols
have no outcome and are not counted; regime multipliers and the deterministic-model haircut are not
attributed (not stored per decision); gross P&L only.

**Response** (`contracts/v1/intelligence_gate_value.json`, abridged):

```json
{
  "method_version": "intel-gate-value-v2",
  "environment": "paper",
  "verdict": {"verdict": "COLLECTING", "reason": "...", "evaluable_sessions": 0, "gated_trades": 0,
              "significance": {"n": 0, "resamples": 5000, "seed": 1729, "mean": null,
                               "ci_low": null, "ci_high": null}},
  "per_tier": {"approved": {"n_trades": 1, "total_pnl": 30.0, "mean_pnl": 30.0, "wins": 1, "win_rate": 1.0}},
  "gate_effect": {"n_evaluable_trades": 1, "total_gate_effect": 0.0, "counterfactual_sources": {"missing": 3}},
  "by_environment": {"paper": {"per_tier": {}, "gate_effect": {}, "n_sessions": 1}},
  "sessions": [{"session_date": "2030-01-02", "complete": false, "gate_effect": 0.0}],
  "trades": [{"symbol": "DDDD", "tier": "doubtful", "tier_source": "ranking", "counterfactual_source": "missing"}],
  "data_availability": {"decision_sessions": 0, "trades_tier_from_ranking": 4},
  "missing": ["No DECISION (decision-attribution) snapshots are stored ..."],
  "definitions": {}, "caveats": []
}
```

---

## Next steps

- [Dashboard Integration Guide](../../guides/dashboard-integration.md) — using timeseries for live charts
- [Strategy Integration Guide](../../guides/strategy-integration.md) — using performance analytics for attribution

---

## `GET /v1/analytics/levers`

**The AI lever registry.** Every way alt-agi changes an ALT-ORB-01 entry is a named lever with a
hard bound. alt-agi levers are reduce-only: they can cut size or skip a symbol, never add risk,
and never touch stops or open positions. For each lever the report gives its observed mode and
whether it helps, measured from what the worker recorded. Deterministic (no LLM), read scope.
Also exposed as the read-only MCP tool `get_lever_registry`.

For every accepted entry the worker (alt-backend migration 0079+) records `lever_effects`: one
entry per lever, in application order, with `qty_before` / `qty_after`. These are exported in
DECISION snapshots and imported after the close. For each realized trade and lever:

```
lever_effect = per_share_pnl × (qty_after − qty_before) × traded_qty / final_qty
```

That is the P&L with the lever minus the P&L without that one step, with the other levers held
fixed. A positive value means the lever helped.

| Lever | Source | Kind | Bound |
|---|---|---|---|
| `doubtful_sizing` | alt-agi | size | ×0.5 on doubtful-tier symbols |
| `market_regime_rule` | rule | size | strategy's own SPY/VIX haircut (reference only) |
| `regime_sizing` | alt-agi | size | only the cut beyond the rule; floored at ×0.5 |
| `predicted_return_scaling` | alt-agi | size | approved tier; ×[0.8, 1.0] |
| `model_haircut` | alt-agi | size | ×0.85 with the deterministic fallback model and the book ≥60% deployed |
| `risk_budget_cap` | rule | size | never above the risk budget (reference only) |
| `eligibility_exclusion` | alt-agi | skip | pre-freeze exclusion; `NOT_MEASURABLE` (excluded symbols have no outcome) |
| `catalyst_veto` | alt-agi | skip | intraday SEC-filing veto (`GET /v1/market-data/catalyst-vetoes`); `NOT_MEASURABLE` |

The verdict follows the same rules as the intelligence-gate check: `COLLECTING` until there are
`min_sessions` (20) complete sessions and `min_applied_trades` (10). After that, `HELPS` or
`HURTS` when the seeded 95% bootstrap CI of the mean session effect excludes 0; otherwise
`NO_DETECTABLE_EFFECT`.

Query parameters: `environment` (default `paper`; enforced against the token), `strategy_id`,
`start`, `end`, `lever_id` (one lever and its trades only), `min_sessions`, `min_applied_trades`.

The worker can switch levers off without a deploy: `ALT_AGI_LEVERS_ENABLED=false` turns off all
alt-agi levers, and `ALT_AGI_LEVERS_DISABLED=<id,...>` turns off individual levers (alt-backend
`kube/configmap.yaml`). A switched-off lever shows `observed_mode: off`.

---

## `GET /v1/market-data/catalyst-vetoes`

**Intraday catalyst veto** (lever `catalyst_veto`). Deterministic, uses public SEC EDGAR data,
read scope. The ORB worker calls it every 60 s after the freeze with the candidates it has not
entered yet. A symbol is vetoed (skip-only) when the issuer's filings accepted since the previous
session's close include:

| Reason | Filing |
|---|---|
| `OFFERING_PRICED` | 424B1 / 424B4 / 424B5. Not 424B2/424B3 (bank note supplements, resale paperwork); ignored for SIC 6000–6299 financials |
| `OFFERING_REGISTERED` | S-1 / F-1 (not amendments, not S-3 shelves); ignored for filers without SIC and trusts (SIC 6189 / 6221 / 6726) |
| `UNREGISTERED_EQUITY_SALE` | 8-K item 3.02 — observe-only (never vetoes) |
| `DELISTING` | 8-K item 3.01, Form 25 / 25-NSE |
| `NON_RELIANCE` | 8-K item 4.02 |
| `BANKRUPTCY` | 8-K item 1.03 |
| `LATE_FILING` | NT 10-K / NT 10-Q / NT 20-F |

8-K items count from the original 8-K only (an 8-K/A re-files an earlier event).

Query: `symbols` (required, comma-separated, at most 30), `session_date` (today ET (default) or the
previous trading day; anything else → 422). Per principal at most `CATALYST_VETO_SYMBOL_BUDGET` symbols
per `CATALYST_VETO_BUDGET_WINDOW_SECONDS` (429 + Retry-After).
Each symbol gets a status: `CHECKED`, `NOT_FOUND` (no EDGAR registrant, e.g. most ETFs) or
`UNAVAILABLE` (the lookup failed; the symbol is **not** vetoed, so the check fails open). Results
are cached 90 s per symbol. EDGAR acceptance times are read as US/Eastern wall-clock time, so a
filing made during the session is never missed.
