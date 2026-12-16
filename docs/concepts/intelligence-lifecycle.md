---
title: Intelligence Lifecycle
description: How an intelligence record moves from PUBLISHED to EXPIRED to SUPERSEDED to PURGED.
---

# Intelligence Lifecycle

An intelligence record isn't just a snapshot of an opinion. It's a timestamped, evidence-linked assertion with a defined validity window, an audit trail, and a supersession chain. Understanding this lifecycle is essential for building a strategy that trusts the data it consumes.

## States

```mermaid
stateDiagram-v2
    direction LR
    [*] --> PUBLISHED : POST /v1/intelligence

    PUBLISHED --> EXPIRED : valid_until passes\n(auto, no job needed)
    PUBLISHED --> SUPERSEDED : another record's\nsupersedes_id = this id

    EXPIRED --> PURGED : POST /v1/db/purge\n(after retention window)
    SUPERSEDED --> PURGED : POST /v1/db/purge\n(after retention window)

    PURGED --> [*]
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

A producer revises one of **its own** records by publishing a new record with
`supersedes_id` pointing to the old one (same strategy, environment and skill). Nothing is
deleted or overwritten. For example, the pipeline's 09:35 run supersedes its own
pre-market regime record with one that includes the opening gap.

The agent tier never supersedes deterministic records: agent principals may only publish
advisory typed outputs (`AdvisoryAnalysis`, `ExecutionAnalysis`, `PerformanceEvaluation`,
experiments), every agent write must carry the `producer_run_id` of an active alt-agi
agent run, and a producer may only supersede records it produced (admin excepted).

**Advisory record written by the agent's post-close debrief:**
```json
{
  "intelligence_id": "agr_5c1e...-advisoryanalysis-1a2b3c4d",
  "producer_run_id": "agr_5c1e...",
  "skill_name": "session-debrief",
  "model_id": "agent:hermes-agent",
  "typed_output_type": "AdvisoryAnalysis",
  "typed_output": {
    "advisory_only": true,
    "analysis_kind": "SESSION_DEBRIEF",
    "reviewed_record_ids": ["<deterministic ranking id>"],
    "observations": [{"statement": "...", "grounded_in": ["<snapshot id>"], "kind": "observation"}],
    "hypotheses": [{"statement": "...", "test_plan": "...", "experiment_id": "exp-..."}]
  },
  "supersedes_id": null
}
```

The deterministic records remain the current records; strategies query them by `skill_name` / `typed_output_type` and never receive advisory records in their place.

## Expiry and purge

**`valid_until`** is set by the producer. The deterministic pipeline sets it to end of the trading day (23:59 ET). Agent advisory records default to 30 days (debriefs and execution analyses 90). When `valid_until` passes, the record stops appearing in default queries automatically — no job or cron needed.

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

This means pipeline runs can be retried safely. If the agent crashes mid-run and restarts, re-publishing the same record with the same content is a no-op, not a data corruption.

`recorded_at` is always assigned by the server at write time. Clients cannot set it. This prevents any possibility of clock skew in the audit trail.

---

## Next steps

- [Source Isolation](source-isolation.md) — why LIVE_ACTUAL and PAPER_ACTUAL intelligence never mix
- [Strategy Integration](../guides/strategy-integration.md) — how to consume intelligence without blocking the order path
- [Admin API](../reference/api/admin.md) — purge, checkpoint, and stats endpoints under Database Admin
