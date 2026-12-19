---
title: Admin API
description: Database lifecycle, quarantine, skill registry, and backend import.
---

# Admin

Admin endpoints manage the database lifecycle, quarantine mislabeled data, inspect skill definitions, and trigger backend imports. These are operational endpoints — not part of the intelligence read/write path.

> [!WARNING]
> `POST /v1/db/purge` with `dry_run=false` permanently deletes records. Always run with `dry_run=true` first to preview what will be deleted.

---

## `GET /v1/db/stats`

Row counts per table, file size, alert status (whether any table exceeds `ALT_AGI_DB_ALERT_ROW_THRESHOLD`), and retention config.

**Auth required:** Yes

**Response:**

```json
{
  "tables": {
    "intelligence": 1240,
    "snapshots": 980,
    "experiments": 12,
    "experiment_results": 8,
    "quarantine_log": 2
  },
  "file_size_mb": 4.2,
  "has_alerts": false,
  "retention": {
    "intel_days": 90,
    "snapshot_days": 90,
    "fixture_days": 7
  }
}
```

---

## `POST /v1/db/purge`

Purge records older than their retention window. Defaults to `dry_run=true` — always preview first.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `dry_run` | boolean | `true` | Preview without deleting. Set `false` to commit. |

**Response:**

```json
{
  "dry_run": true,
  "eligible_intelligence": 142,
  "eligible_snapshots": 89,
  "eligible_fixtures": 12,
  "total_eligible": 243
}
```

**Example:**

```bash
# Preview
curl -X POST "http://localhost:8090/v1/db/purge?dry_run=true" \
  -H "Authorization: Bearer $TOKEN"

# Commit
curl -X POST "http://localhost:8090/v1/db/purge?dry_run=false" \
  -H "Authorization: Bearer $TOKEN"
```

---

## `POST /v1/db/checkpoint`

Flush the DuckDB WAL and write a clean checkpoint file. Run this before taking a file-level backup.

**Auth required:** Yes

**Example:**

```bash
# Checkpoint, then copy the .duckdb file
curl -X POST http://localhost:8090/v1/db/checkpoint \
  -H "Authorization: Bearer $TOKEN"
cp /data/intelligence.duckdb /backups/intelligence-$(date +%Y%m%d).duckdb
```

---

## `POST /v1/quarantine/snapshots/{snapshot_id}`

Reclassify a snapshot to `QUARANTINED_FIXTURE`. Preserves the record for audit but excludes it from all retrieval going forward. Use for mislabeled or seeded test data that ended up in production.

**Auth required:** Yes

**Request body:**

```json
{
  "reason": "SEEDED_TEST_DATA",
  "note": "Imported from test database — not real paper trading observations"
}
```

---

## `GET /v1/quarantine/log`

List all quarantined records with reasons and timestamps.

**Auth required:** Yes

---

## `GET /v1/skills`

List all registered skill definitions (repository metadata only — not runtime discovery).

**Auth required:** Yes

**Response:** Array of skill objects with `name`, `version`, `description`, `typed_output_type`.

---

## `GET /v1/skills/{name}`

Retrieve a single skill definition by name.

**Auth required:** Yes

**Example:**

```bash
curl http://localhost:8090/v1/skills/market-regime \
  -H "Authorization: Bearer $TOKEN"
```

---

## `POST /v1/import/backend`

Trigger an import from the alt-backend intelligence-export API. Requires `ALT_AGI_BACKEND_BASE_URL` to be configured. Rejects data from backends with `is_production_deployment: false`.

**Auth required:** Yes

**Response:** `503 Service Unavailable` when `BACKEND_BASE_URL` is not configured.

---

## Next steps

- [Backup and restore](../../deployment/backup-restore.md) — backup format and the `db-restore` CLI
- [Configuration Reference](../configuration.md) — retention window settings, `DB_ALERT_ROW_THRESHOLD`
- [Source Isolation](../../concepts/source-isolation.md) — `QUARANTINED_FIXTURE` behavior
