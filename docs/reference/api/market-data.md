---
title: Market Data API
description: Proxied market data with 5-minute caching — Yahoo Finance, SEC EDGAR, Marketaux (+ Yahoo headline RSS fallback), TickerTrace, TradingView.
---

# Market Data

alt-agi proxies several market data sources with 5-minute caching. Never call these upstream sources directly from your strategy — use these endpoints to avoid rate limit issues and get consistent caching.

> [!NOTE]
> All endpoints return a `source_type` field. Market data from public sources is always `PUBLIC_OBSERVATION` — shared across all strategy environments.

---

## `GET /v1/market-data/daily`

Yahoo Finance OHLCV bars for one or more symbols. Cached 5 minutes.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `symbols` | string | — | Comma-separated tickers (e.g. `SPY,QQQ,IWM,VIX`). |
| `days` | integer | `10` | Number of trading days of history. |

**Example:**

```bash
curl "http://localhost:8090/v1/market-data/daily?symbols=SPY,QQQ,VIX&days=10" \
  -H "Authorization: Bearer $TOKEN"
```

---

## `GET /v1/market-data/regime-inputs`

Pre-formatted SPY + QQQ + VIX bars ready for the `market-regime` skill. Saves the skill from making multiple calls.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `days` | integer | `10` | Days of history. |

**Response includes:** `spy_returns`, `spy_realized_vol_annualized`, `spy_above_sma_200`, `vix_latest_close`, `source_type`.

---

## `GET /v1/market-data/sec-filings`

SEC EDGAR filing proxy. Rate-throttled at 100ms between requests per SEC policy.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `symbol` | string | — | Ticker to look up (e.g. `NVDA`). |
| `forms` | string | `8-K` | Comma-separated form types (e.g. `8-K,10-Q`). |
| `max_results` | integer | `5` | Maximum filings to return. |

> [!NOTE]
> Set `SEC_EDGAR_USER_AGENT` to a contact email/app identifier to avoid being rate-throttled by the SEC.

**Example:**

```bash
curl "http://localhost:8090/v1/market-data/sec-filings?symbol=NVDA&forms=8-K&max_results=5" \
  -H "Authorization: Bearer $TOKEN"
```

---

## `GET /v1/market-data/news`

Symbol news with a provider fallback (`services/news.py`):

1. **Marketaux** (licensed, entity-tagged, relevance-scored) when `MARKETAUX_API_TOKEN` is set and it answers.
2. **Yahoo headline RSS** otherwise (free, keyless): one request per symbol (a multi-symbol query mixes in
   unrelated stories), each item kept only if it names the ticker (`$TSLA`, `(TSLA)`, `NASDAQ: TSLA`, or a bare
   `TSLA` for 3+ letter tickers) or the registrant's name core from SEC (`Tesla, Inc.` → `tesla`). Headlines only:
   no entity tags or sentiment. 5 s per request, 8 s per call; symbols not answered in time are `timeout` errors.

`provider` in the response names who answered; every article carries its own `provider`, and Yahoo articles a
`relevance` (`ticker`|`name`). A Marketaux that is simply not configured is not an error when Yahoo answers; a
Marketaux that failed stays in `data_errors` (`partial`). Both down → `unavailable`, never "no news".
`ALT_AGI_NEWS_FALLBACK_ENABLED=false` keeps Marketaux only.

Catalyst research keeps classifying from Marketaux only; when it has no news it records what the Yahoo
headlines would have classified as `news_shadow_*` fields on each catalyst item (never status, type or boost).

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `symbols` | string | — | Comma-separated tickers. |
| `max_articles` | integer | `10` | Maximum articles to return (1–50). |
| `provider` | string | `auto` | `auto` (Marketaux, else Yahoo), `marketaux` or `yahoo` only. |

---

## `GET /v1/market-data/etf-flow`

TickerTrace institutional ETF flow data — 1-day lag for 71 actively-managed ETFs. No API key required.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `symbol` | string | — | Ticker to query (e.g. `NVDA`). Returns which funds are buying/selling. |
| `period` | string | — | `daily` for top-movers list. |
| `limit` | integer | `10` | Used with `period=daily`. |

**Example:**

```bash
# Which funds are buying NVDA?
curl "http://localhost:8090/v1/market-data/etf-flow?symbol=NVDA" \
  -H "Authorization: Bearer $TOKEN"
```

---

## `GET /v1/market-data/gap-scanner`

TradingView gap scanner output — stocks gapping above a threshold with elevated relative volume. Used as a pre-filter for ORB candidates at market open.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `min_gap_pct` | number | `2.0` | Minimum gap percentage. |
| `min_rvol` | number | `1.5` | Minimum relative volume. |
| `limit` | integer | `20` | Maximum results. |

**Example:**

```bash
curl "http://localhost:8090/v1/market-data/gap-scanner?min_gap_pct=3&min_rvol=2&limit=20" \
  -H "Authorization: Bearer $TOKEN"
```

---

## `GET /v1/market-data/sector-uptrend`

Percentage of 15 sector ETFs in confirmed uptrend (Price > SMA50 > SMA200). Structural breadth signal beyond SPY counts.

**Auth required:** Yes

**Response:**

```json
{
  "uptrend_pct": "73.3",
  "verdict": "HEALTHY",
  "confirmed_count": 11,
  "total_sectors": 15,
  "sectors": {
    "XLK": "CONFIRMED_UPTREND",
    "XLF": "CONFIRMED_UPTREND",
    "XLU": "NO_UPTREND"
  }
}
```

---

## `GET /v1/market-data/intraday`

Intraday OHLCV bars from Yahoo Finance. Cached 5 minutes.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `symbol` | string | — | Required. Single ticker. |
| `interval` | string | `5m` | Bar interval: `1m`, `5m`, `15m`, `30m`, `60m`. |
| `days` | integer | `1` | Days of intraday history (max 7 for 1m, 60 for 60m). |

**Example:**

```bash
curl "http://localhost:8090/v1/market-data/intraday?symbol=SPY&interval=5m&days=2" \
  -H "Authorization: Bearer $TOKEN"
```

---

## `GET /v1/market-data/earnings-calendar`

Upcoming earnings dates and EPS/revenue estimates from Yahoo Finance. Cached 60 minutes per symbol.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `symbols` | string | — | Comma-separated tickers. |
| `days` | integer | `14` | Lookahead window in calendar days. |

---

## `GET /v1/market-data/economic-calendar`

FOMC meeting dates from the Federal Reserve public calendar. Cached 24 hours.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `days` | integer | `30` | Lookahead window in calendar days. |

---

## Next steps

- [Pipeline Setup Guide](../../guides/pipeline-setup.md) — the market-regime skill uses `regime-inputs` automatically
- [Configuration Reference](../configuration.md) — `MARKETAUX_API_TOKEN`, `SEC_EDGAR_USER_AGENT`
