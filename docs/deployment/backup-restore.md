---
title: Backup and restore
description: Consistent DuckDB backups taken by the owning process, and the offline restore procedure.
---

# Backup and restore

DuckDB lets exactly **one process** open the database file. A second process
(a sidecar, `duckdb` CLI, or `cp` while writes are in flight) either fails to
open it or copies an inconsistent file. Backups are therefore taken **inside
the running alt-agi process**, on the same single writer thread as every other
database operation.

## What a backup is

`POST /v1/db/backup` (admin scope) does, serialised with all other DB work:

1. `CHECKPOINT` — flush the WAL.
2. `EXPORT DATABASE '<BACKUP_DIR>/.partial-alt-agi-<UTC timestamp>' (FORMAT PARQUET)` —
   schema (`schema.sql`), load script (`load.sql`) and one Parquet file per table.
3. Write `manifest.json` (row count per table, DuckDB version, timestamp).
4. Atomically rename to `<BACKUP_DIR>/alt-agi-<UTC timestamp>`. A crash mid-backup
   leaves only a `.partial-*` directory, never a half-written "complete" backup.
5. Delete the oldest `alt-agi-*` directories beyond `ALT_AGI_BACKUP_RETENTION_COUNT`.
   Other directories in `BACKUP_DIR` are never touched.

Every backup call is recorded in the admin audit log (`GET /v1/audit/admin`).

| Setting | Default | Meaning |
|---|---|---|
| `ALT_AGI_BACKUP_DIR` | `/data/backups` | Lives on the data volume. It must be writable (it is, with a read-only root filesystem) |
| `ALT_AGI_BACKUP_RETENTION_COUNT` | `7` | Number of newest backups kept |
| `ALT_AGI_BACKUP_SCHEDULE_ENABLED` | `true` | Run a backup automatically every NYSE trading day |
| `ALT_AGI_BACKUP_SCHEDULE_TIME_ET` | `16:30` | US/Eastern time for the daily backup, after the 16:00 close |

```bash
# On-demand backup
curl -X POST -H "Authorization: Bearer $ADMIN_TOKEN" http://127.0.0.1:8090/v1/db/backup
# List backups
curl -H "Authorization: Bearer $ADMIN_TOKEN" http://127.0.0.1:8090/v1/db/backups
```

> [!IMPORTANT]
> Backups sit on the same volume as the database, so they protect against
> corruption, bad purges and bad upgrades, but **not** against losing the volume.
> Copying the newest `alt-agi-*` directory off the host is an operations task
> (rrbanda/alt-infra). The backup directories are consistent even when the live
> `.duckdb` file next to them is not.

## Restore procedure (offline)

Restore always creates a **new** database file and verifies row counts against
the manifest. It refuses to overwrite an existing file.

The restore is the `db-restore` CLI of the **same image** as the running alt-agi
(same DuckDB version), run while alt-agi is stopped, against the data volume:

```bash
python -m alt_agi db-restore \
  --from /data/backups/alt-agi-20261216T213000000000Z \
  --to   /data/intelligence.restored.duckdb
# -> prints {"verified": true, "tables": {...}}; exit code 1 on any mismatch
```

Then the restored file replaces `intelligence.duckdb` (keep the old file and its
`.wal` until the restore is checked), alt-agi starts again, and `/health`,
`/v1/db/stats` and `/v1/risk/status` are checked. The host-side procedure (stopping
the pod, the one-off container, swapping files on the volume) lives in
rrbanda/alt-infra `ops/DEPLOYMENT.md`.

Notes:

- **Kill switch:** the halt state and its append-only history are part of the
  backup (`risk_halt_state`, `risk_halt_events`). After a restore, check
  `/v1/risk/status`. If trading was halted when the backup was taken, it is
  halted again after the restore.
- **DuckDB version:** restore with an image whose DuckDB version is the same as,
  or newer than, the `duckdb_version` in `manifest.json`. `duckdb` is pinned
  exactly in `pyproject.toml` for this reason.
- **Upgrades:** always take a backup before deploying an image that changes the
  DuckDB pin. `EXPORT DATABASE` output (Parquet + SQL) can be read across DuckDB
  versions; the native `.duckdb` file format may not be.

## Verification in CI

`tests/integration/test_backup_restore.py` exports a seeded database, imports it
into a new file, checks that row counts match the manifest (and that a corrupted
manifest is detected), checks retention pruning, and runs the `db-restore` CLI.
