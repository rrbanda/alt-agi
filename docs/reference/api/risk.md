---
title: Risk API
description: Kill switch and position sizing for strategy engines.
---

# Risk

The risk endpoints give strategy engines a kill switch and an ATR-based position sizing calculator. Poll `/v1/risk/status` before entering any position.

> [!WARNING]
> Halt state is in-memory. A container restart clears the halt and restores `trading_allowed: true`. Do not rely solely on the halt flag for hard safety limits — treat it as an advisory signal layered on top of your own circuit breakers.

---

## `GET /v1/risk/status`

Returns the current trading halt state.

**Auth required:** Yes

**Response:**

```json
{
  "trading_allowed": true,
  "halt_reason": null,
  "halted_at": null,
  "reinstated_at": null,
  "set_by": null,
  "checked_at": "2024-01-15T09:35:00Z"
}
```

**Fail-safe:** Treat any non-200 response (network error, timeout, 5xx) as a halt signal.

**Example:**

```bash
curl http://localhost:8090/v1/risk/status \
  -H "Authorization: Bearer $TOKEN"
```

---

## `POST /v1/risk/halt`

Set or clear the trading halt.

**Auth required:** Yes

**Request body — halt trading:**

```json
{
  "halt": true,
  "reason": "Circuit breaker — VIX spike above 35",
  "set_by": "risk-monitor"
}
```

**Request body — reinstate trading:**

```json
{"halt": false}
```

**Example:**

```bash
# Halt
curl -X POST http://localhost:8090/v1/risk/halt \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"halt": true, "reason": "Manual halt — reviewing fills", "set_by": "admin"}'

# Reinstate
curl -X POST http://localhost:8090/v1/risk/halt \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"halt": false}'
```

---

## `GET /v1/risk/position-size`

ATR-based Kelly position sizing capped at a maximum equity fraction. Returns the number of shares and notional value that keeps risk within your specified parameters.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `symbol` | string | Yes | — | Ticker symbol (informational only). |
| `account_equity` | number | Yes | — | Total account equity in dollars. |
| `entry_price` | number | Yes | — | Intended entry price. |
| `stop_loss` | number | Yes | — | Hard stop loss price. Stop distance = `entry_price - stop_loss`. |
| `risk_pct` | number | No | `0.01` | Maximum risk per trade as a decimal fraction (0.01 = 1%). |
| `max_fraction` | number | No | `0.10` | Maximum position size as a fraction of equity (0.10 = 10%). |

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

`capped: true` means the Kelly fraction exceeded `max_fraction` and was capped — the position is smaller than pure Kelly would suggest.

**Example:**

```bash
curl "http://localhost:8090/v1/risk/position-size?symbol=NVDA&account_equity=50000&entry_price=890.00&stop_loss=877.50&risk_pct=0.01" \
  -H "Authorization: Bearer $TOKEN"
```

---

## Next steps

- [Strategy Integration Guide](../../guides/strategy-integration.md) — wiring the kill switch into your execution loop
- [Production Deployment](../../deployment/production.md) — runtime constraints (the halt state persists in DuckDB)
