---
title: Intelligence API
description: Read and write typed intelligence records — the core of alt-agi.
---

# Intelligence

The intelligence endpoints are the core of alt-agi. Every assessment, ranking, and signal is stored as a typed intelligence record. Records are immutable after write; supersession creates a new record pointing to the old one.

> [!NOTE]
> All endpoints require `Authorization: Bearer <token>`. Base URL: `http://localhost:8090` (set via `ALT_AGI_API_URL`).

---

## `POST /v1/intelligence`

Publish a new intelligence record. `typed_output` is validated against the declared `typed_output_type` at write time — an invalid schema returns `422` with the specific field error; nothing is stored silently malformed.

**Auth required:** Yes

**Request body:**

| Field | Required | Description |
|---|---|---|
| `intelligence_id` | Yes | Unique record ID. Use deterministic IDs (e.g. `market-regime-2024-01-15-ALT-ORB-01`) for safe retries. |
| `skill_name` | Yes | Skill that produced this record (e.g. `market-regime`). |
| `typed_output_type` | Yes | One of 16 supported types — see [Typed Outputs](../../concepts/typed-outputs.md). |
| `typed_output` | Conditional | Required when `status` is `COMPLETE`. Must conform to `typed_output_type` schema. |
| `strategy_id` | Yes | Strategy scope (e.g. `ALT-ORB-01`). |
| `environment` | Yes | `paper` or `live`. Enforces source isolation at retrieval. |
| `as_of` | Yes | Timezone-aware ISO 8601 datetime. When this intelligence is valid from. |
| `valid_until` | Yes | Must be after `as_of`. Records past this time are excluded from active queries. |
| `status` | Yes | `COMPLETE`, `PARTIAL`, or `INSUFFICIENT_DATA`. |
| `supersedes_id` | No | ID of the record this supersedes. Used by LLM tier to override deterministic output. |
| `context` | Yes | `StrategyContext` object — `installation_id`, `source_type`, `config_digest`, etc. |
| `evidence` | Yes | List of `EvidenceEntry` objects linking to raw data sources. |

**Response:**

- `201 Created` — new record stored
- `200 OK` — idempotent match (same ID, same content already exists)
- `409 Conflict` — same ID with different content

```json
{"created": true, "intelligence_id": "market-regime-2024-01-15-ALT-ORB-01"}
```

**Example:**

```bash
curl -X POST http://localhost:8090/v1/intelligence \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "intelligence_id": "market-regime-2024-01-15-ALT-ORB-01",
    "skill_name": "market-regime",
    "typed_output_type": "MarketRegimeAssessment",
    "strategy_id": "ALT-ORB-01",
    "environment": "paper",
    "status": "COMPLETE",
    "as_of": "2024-01-15T09:35:00Z",
    "valid_until": "2024-01-15T16:00:00Z",
    "typed_output": {
      "direction": "BULLISH",
      "structure": "TRENDING",
      "volatility": "NORMAL",
      "methodology_id": "market-regime-v1",
      "methodology_version": "1.0.0",
      "observation_window_days": 10,
      "quantitative_features": {},
      "evidence_ids": ["ev-01"]
    },
    "context": {
      "installation_id": "pipeline-runner-01",
      "environment": "paper",
      "strategy_id": "ALT-ORB-01",
      "strategy_version": "1.0.0",
      "config_digest": "abc123",
      "source_type": "PUBLIC_OBSERVATION"
    },
    "evidence": [{
      "evidence_id": "ev-01",
      "source": "alt-agi-analytics",
      "source_reference": "/v1/analytics/market",
      "observed_at": "2024-01-15T09:35:00Z",
      "available_at": "2024-01-15T09:35:00Z",
      "description": "SPY 10-day realized vol 0.18"
    }],
    "summary": "BULLISH TRENDING market, NORMAL volatility"
  }'
```

---

## `GET /v1/intelligence`

List active intelligence records. Excludes expired and fixture records by default. Source isolation is enforced: `LIVE_ACTUAL` records only appear when `environment=live`; `PAPER_ACTUAL` only when `environment=paper`.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `strategy_id` | string | — | Filter by strategy. |
| `environment` | string | — | `paper` or `live`. Applies source isolation rules. |
| `skill_name` | string | — | Filter by skill (e.g. `market-regime`). |
| `typed_output_type` | string | — | Filter by output type (e.g. `MarketRegimeAssessment`). |
| `exclude_expired` | boolean | `true` | Exclude records past `valid_until`. |
| `exclude_fixtures` | boolean | `true` | Exclude `SYNTHETIC_FIXTURE` and `QUARANTINED_FIXTURE`. |
| `updated_since` | datetime | — | Only records with `recorded_at` ≥ this value. Use for incremental sync. |
| `limit` | integer | `50` | Maximum records to return. |

**Example:**

```bash
# Current market-regime intelligence for a strategy
curl "http://localhost:8090/v1/intelligence?strategy_id=ALT-ORB-01&environment=paper&skill_name=market-regime" \
  -H "Authorization: Bearer $TOKEN"

# Incremental sync — only new records since last poll
curl "http://localhost:8090/v1/intelligence?strategy_id=ALT-ORB-01&updated_since=2024-01-15T09:00:00Z" \
  -H "Authorization: Bearer $TOKEN"
```

---

## `GET /v1/intelligence/{intelligence_id}`

Retrieve a single record by ID.

**Auth required:** Yes

---

## `GET /v1/intelligence/history`

Full audit trail including superseded and expired records. Use this for debugging and audit — not for active intelligence consumption.

**Auth required:** Yes

**Query parameters:** `strategy_id`, `environment`, `skill_name`, `limit` (default `50`).

---

## `GET /v1/intelligence/skill-coverage`

How often each skill has published records for a strategy. Used for dashboard skill health panels.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `strategy_id` | string | Yes | Strategy to check coverage for. |

**Response:**

```json
{
  "skill_coverage": {
    "market-regime": {
      "last_published": "2024-01-15T14:30:00Z",
      "total_records": 42
    },
    "catalyst-research": {
      "last_published": "2024-01-15T14:32:00Z",
      "total_records": 38
    }
  }
}
```

---

## `GET /v1/intelligence/generating`

Active LLM generation entries with a 120-second TTL. Lets dashboards show "CandidateRanking is being generated..." rather than treating silence as an error.

**Auth required:** Yes

**Response:**

```json
{
  "generating": [
    {
      "typed_output_type": "CandidateRanking",
      "started_at": "2024-01-15T09:35:12Z",
      "producer": "pipeline-runner-01"
    }
  ],
  "count": 1
}
```

---

## `GET /v1/intelligence/export`

Bulk export of intelligence records as NDJSON (one JSON object per line). Use for offline analysis in notebooks or backtesting pipelines.

**Auth required:** Yes

**Query parameters:** `strategy_id`, `environment`, `skill_name`, `start_date`, `end_date`, `format` (`jsonl` or `json`).

**Example:**

```bash
# Export 90 days of intelligence for analysis
curl "http://localhost:8090/v1/intelligence/export?strategy_id=ALT-ORB-01&days=90" \
  -H "Authorization: Bearer $TOKEN" \
  > intelligence.jsonl
```

---

## Next steps

- [Intelligence Lifecycle](../../concepts/intelligence-lifecycle.md) — understand PUBLISHED, SUPERSEDED, EXPIRED, and PURGED states
- [Source Isolation](../../concepts/source-isolation.md) — why `environment` matters for retrieval
- [Typed Outputs](../../concepts/typed-outputs.md) — all 16 output types with field tables
- [Strategy Integration Guide](../../guides/strategy-integration.md) — how to consume intelligence in a hot path without blocking
