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
> Copy the newest `alt-agi-*` directory off the host on a schedule, e.g.
> `podman volume export alt-agi-data | gzip > alt-agi-data-$(date +%F).tar.gz`
> run **after** the daily backup. The exported backup directories are consistent
> even if the live `.duckdb` file inside the tarball is not.

## Restore procedure (offline)

Restore always creates a **new** database file and verifies row counts against
the manifest. It refuses to overwrite an existing file.

```bash
# 0. Pick the backup to restore
podman volume inspect alt-agi-data --format '{{.Mountpoint}}'
ls <mountpoint>/backups/

# 1. Stop alt-agi. DuckDB's single-process lock requires this.
podman pod stop alt-agi            # kube play deployment
# podman compose stop alt-agi      # compose deployment

# 2. Restore into a new file with the same image (same DuckDB version),
#    using a one-off container that mounts the data volume
podman run --rm --read-only --tmpfs /tmp \
  -v alt-agi-data:/data \
  ghcr.io/rrbanda/alt-agi:<same-sha-as-running> \
  python -m alt_agi.cli db-restore \
    --from /data/backups/alt-agi-20261216T213000000000Z \
    --to   /data/intelligence.restored.duckdb
#    -> prints {"verified": true, "tables": {...}}; exit code 1 on any mismatch

# 3. Swap files. Keep the old file until you have checked the restore.
podman run --rm -v alt-agi-data:/data docker.io/library/busybox sh -c '
  mv /data/intelligence.duckdb     /data/intelligence.pre-restore.duckdb &&
  { [ ! -f /data/intelligence.duckdb.wal ] || mv /data/intelligence.duckdb.wal /data/intelligence.pre-restore.duckdb.wal; } &&
  mv /data/intelligence.restored.duckdb /data/intelligence.duckdb'

# 4. Start alt-agi and verify
podman pod start alt-agi
curl -s http://127.0.0.1:8090/health
curl -s -H "Authorization: Bearer $READ_TOKEN" http://127.0.0.1:8090/v1/db/stats
curl -s -H "Authorization: Bearer $READ_TOKEN" http://127.0.0.1:8090/v1/risk/status
```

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
