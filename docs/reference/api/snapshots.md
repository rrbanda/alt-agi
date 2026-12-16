---
title: Snapshots API
description: Write and read observation snapshots — the raw input that intelligence records cite as evidence.
---

# Snapshots

Snapshots are raw observations published by strategy engines and backends. Intelligence records reference them via `input_snapshot_ids` and `evidence` entries, creating a traceable chain from raw data to assessed intelligence.

---

## `POST /v1/snapshots`

Write a new observation snapshot.

**Auth required:** Yes

**Request body:**

| Field | Required | Description |
|---|---|---|
| `snapshot_id` | Yes | Unique snapshot ID. Use deterministic IDs for idempotency. |
| `strategy_id` | Yes | Strategy scope. |
| `snapshot_type` | Yes | One of 10 types: `CANDIDATES`, `EXECUTIONS`, `PERFORMANCE`, `MARKET_DATA`, `SEC_FILING`, `NEWS`, `PORTFOLIO`, `ORDERS`, `DECISIONS`, `CUSTOM`. |
| `source_type` | Yes | Provenance tier — `PAPER_ACTUAL`, `LIVE_ACTUAL`, `PUBLIC_OBSERVATION`, etc. |
| `quality` | Yes | `COMPLETE`, `PARTIAL`, or `UNAVAILABLE`. |
| `observed_at` | Yes | Timezone-aware datetime when this data was observed. |
| `available_at` | Yes | Must be ≥ `observed_at`. When this data became retrievable. |
| `payload` | Yes | The raw observation data as a JSON object. |

**Response:** `201 Created` (new) or `200 OK` (idempotent match).

**Example:**

```bash
curl -X POST http://localhost:8090/v1/snapshots \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "snapshot_id": "candidates-2024-01-15-ALT-ORB-01",
    "strategy_id": "ALT-ORB-01",
    "snapshot_type": "CANDIDATES",
    "source_type": "PAPER_ACTUAL",
    "quality": "COMPLETE",
    "observed_at": "2024-01-15T09:35:00Z",
    "available_at": "2024-01-15T09:35:00Z",
    "payload": {
      "candidates": [
        {"symbol": "NVDA", "relative_volume": 3.5, "gap_pct": 4.2},
        {"symbol": "AAPL", "relative_volume": 1.8, "gap_pct": 2.1}
      ],
      "session_date": "2024-01-15"
    }
  }'
```

---

## `GET /v1/snapshots`

List snapshots with optional filters.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `strategy_id` | string | — | Filter by strategy. |
| `snapshot_type` | string | — | Filter by type (e.g. `CANDIDATES`). |
| `source_type` | string | — | Filter by provenance. |
| `limit` | integer | `50` | Maximum to return. |

---

## `GET /v1/snapshots/{snapshot_id}`

Retrieve a single snapshot by ID.

**Auth required:** Yes

---

## Next steps

- [Intelligence Lifecycle](../../concepts/intelligence-lifecycle.md) — how snapshots feed into intelligence records via the evidence chain
- [Source Isolation](../../concepts/source-isolation.md) — which `source_type` to use
- [Strategy Integration Guide](../../guides/strategy-integration.md) — publishing candidate and execution snapshots
