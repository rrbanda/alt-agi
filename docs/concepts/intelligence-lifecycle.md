---
title: Intelligence Lifecycle
description: How an intelligence record moves from PUBLISHED to EXPIRED to SUPERSEDED to PURGED.
---

# Intelligence Lifecycle

An intelligence record isn't just a snapshot of an opinion. It's a timestamped, evidence-linked assertion with a defined validity window, an audit trail, and a supersession chain. Understanding this lifecycle is essential for building a strategy that trusts the data it consumes.

## States

```
  POST /v1/intelligence
         │
         ▼
   ┌───────────┐    valid_until passes    ┌─────────┐
   │ PUBLISHED │ ─────────────────────▶  │ EXPIRED │
   └─────┬─────┘                         └────┬────┘
         │                                    │
         │  another record's                  │  POST /v1/db/purge
         │  supersedes_id = this one's id     │
         ▼                                    ▼
   ┌────────────┐                        ┌────────┐
   │ SUPERSEDED │ ──────────────────────▶│ PURGED │
   └────────────┘    (after retention    └────────┘
                      window expires)
```

**PUBLISHED** — the record exists, `valid_until` is in the future, and it is not superseded. The default `GET /v1/intelligence` query returns only PUBLISHED records.

**EXPIRED** — `valid_until` has passed. The record is still in DuckDB (never auto-deleted), but excluded from default queries. Pass `exclude_expired=false` to retrieve it.

**SUPERSEDED** — a newer record for the same `strategy_id` and `skill_name` has `supersedes_id` pointing to this one. Superseded records are excluded from default queries. Both the original and the superseding record are retained in DuckDB for audit purposes.

**PURGED** — deleted by `POST /v1/db/purge`. Records become purge-eligible after `ALT_AGI_INTEL_RETENTION_DAYS` days (default: 90). Always run with `dry_run=true` first to preview what will be deleted.

## The evidence chain

Every intelligence record carries a list of `EvidenceEntry` objects. Each entry represents a piece of information the producer used to form its conclusion.

```json
{
  "evidence_id": "ev-spy-2024-01-15",
  "source": "yahoo_finance",
  "source_reference": "SPY 2024-01-15 OHLCV",
  "observed_at": "2024-01-15T14:30:00Z",
  "available_at": "2024-01-15T14:30:05Z",
  "description": "SPY daily close: 476.32, volume: 82M",
  "content_digest": "a3f8..."
}
```

**`observed_at`** — when the data point was generated in the world. For a market data bar, this is when the bar closed.

**`available_at`** — when the data first became accessible to the pipeline. A 10-K filing might be *observed* at filing date but not *available* until the SEC EDGAR API returns it hours later. This distinction matters for point-in-time correctness in backtests.

**Why future evidence is rejected** — if `observed_at` is after the record's `as_of` timestamp, the producer is claiming to have used data that didn't exist yet. This is rejected at write time (`HTTP 422`) to prevent lookahead bias from entering the intelligence store.

**`content_digest`** — a SHA-256 hash of the evidence payload. When you retrieve a record, you can verify that the evidence hasn't changed since it was written.

## Supersession pattern

When Hermes runs after the deterministic pipeline, it publishes a new record with `supersedes_id` pointing to the deterministic one. This is how the two-tier system works without deleting or overwriting records.

**Tier 1 record (deterministic):**
```json
{
  "intelligence_id": "intel-regime-2024-01-15-det",
  "skill_name": "market-regime",
  "model_id": "deterministic",
  "as_of": "2024-01-15T14:30:00Z",
  "valid_until": "2024-01-15T23:59:59Z",
  "typed_output": {
    "direction": "BULLISH",
    "structure": "TRENDING",
    "volatility": "NORMAL"
  },
  "supersedes_id": null
}
```

**Tier 2 record (Hermes):**
```json
{
  "intelligence_id": "intel-regime-2024-01-15-llm",
  "skill_name": "market-regime",
  "model_id": "hermes",
  "as_of": "2024-01-15T14:35:00Z",
  "valid_until": "2024-01-15T23:59:59Z",
  "typed_output": {
    "direction": "BULLISH",
    "structure": "TRENDING",
    "volatility": "NORMAL",
    "quantitative_features": {
      "spy_rsi_14": 62.3,
      "sector_breadth": 0.78,
      "ftd_count_last_25": 2
    }
  },
  "supersedes_id": "intel-regime-2024-01-15-det"
}
```

After this write, the default query returns only the Hermes record. The deterministic record is still in DuckDB and visible via `GET /v1/intelligence/history`.

The strategy engine doesn't need to know which tier produced the record it reads. It queries by `skill_name` and gets the best available record for that moment.

## Expiry and purge

**`valid_until`** is set by the producer. The deterministic pipeline sets it to end of the trading day (23:59 ET). Hermes skills typically set it to 4–6 hours. When `valid_until` passes, the record stops appearing in default queries automatically — no job or cron needed.

**Retention and purge** — `POST /v1/db/purge` deletes records that are both expired and older than the retention window. The retention windows:

| Record type | Env var | Default |
|---|---|---|
| Intelligence records | `ALT_AGI_INTEL_RETENTION_DAYS` | 90 days |
| Snapshots | `ALT_AGI_SNAPSHOT_RETENTION_DAYS` | 90 days |
| Fixture/quarantine records | `ALT_AGI_FIXTURE_RETENTION_DAYS` | 7 days |

Always preview first:

```bash
# Preview — no changes made
curl -X POST http://localhost:8090/v1/db/purge?dry_run=true \
  -H "Authorization: Bearer $TOKEN"

# Commit purge
curl -X POST http://localhost:8090/v1/db/purge?dry_run=false \
  -H "Authorization: Bearer $TOKEN"
```

## Idempotency

> [!NOTE]
> Same `intelligence_id` + same content → HTTP 200 (`{"status": "exists"}`). Safe to retry.
> Same `intelligence_id` + different content → HTTP 409 ConflictError. The record is never silently overwritten; use a new ID.

The write layer enforces strong idempotency rules:

- **Same `intelligence_id`, same content** → returns `{"status": "exists"}` with HTTP 200. Safe to retry.
- **Same `intelligence_id`, different content** → returns HTTP 409 ConflictError. The record is not modified. The caller must use a new ID.

This means pipeline runs can be retried safely. If Hermes crashes mid-run and restarts, re-publishing the same record with the same content is a no-op, not a data corruption.

`recorded_at` is always assigned by the server at write time. Clients cannot set it. This prevents any possibility of clock skew in the audit trail.

---

## Next steps

- [Source Isolation](source-isolation.md) — why LIVE_ACTUAL and PAPER_ACTUAL intelligence never mix
- [Strategy Integration](../guides/strategy-integration.md) — how to consume intelligence without blocking the order path
- [Admin API](../reference/api/admin.md) — purge, checkpoint, and stats endpoints under Database Admin
