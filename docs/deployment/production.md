---
title: Production
description: Where production lives, and the runtime constraints the alt-agi image imposes.
---

# Production

alt-agi is **source code only**. Production, and every other running deployment, is defined
and operated from the private ops repository **rrbanda/alt-infra**: pinned image digests with
provenance verification, a boot test of the exact digest with the rendered config, vault
secrets, the alt-agi / Hermes pods, host jobs and the market-hours deploy window. See its
`ops/DEPLOYMENT.md`.

## What the image provides to operations

| Command (run in the pinned image) | Output | Consumed by |
|---|---|---|
| `python -m alt_agi export-hermes-config DEST [--instance engineer]` | `DEST/config.yaml`, `DEST/profiles/…`, `DEST/skills/` (engineer: `DEST/gitconfig`) | Hermes pods (read-only mounts) |
| `python -m alt_agi hermes-cron-sync --apply --prune [--instance engineer]` | Hermes `/api/jobs` converged to `cron-jobs.yaml` | deploy step after Hermes is healthy |
| `python -m alt_agi export-alert-rules DEST` | `DEST/alt-agi.rules.yml` | Prometheus |
| `python -m alt_agi export-issue-filer DEST` | `DEST/file_agent_issues.py` (stdlib only; needs an authenticated `gh`) | host issue-filer job |
| `python -m alt_agi db-restore --from … --to …` | a verified restored DuckDB file | restore procedure ([Backup and restore](backup-restore.md)) |

## Runtime constraints

- **Exactly one alt-agi process per DuckDB file.** Never run more than one uvicorn worker or
  replica. DuckDB holds an exclusive file lock.
- The database lives on a persistent volume (`ALT_AGI_DB_PATH`, default
  `/data/intelligence.duckdb`). Back it up with `POST /v1/db/backup` or the daily schedule, never by
  copying the live file.
- In `production` alt-agi **refuses to start** on unsafe configuration: no or placeholder tokens,
  CORS `*`, an incomplete agent tier, conflicting role principals, a public agent principal with
  account access, and more (`main.py::_validate_startup_config`, summarised in `AGENTS.md`).
  alt-infra boot-tests every release with its rendered config for this reason.
- The image runs as a non-root user with a read-only root filesystem. It writes only `/data`
  and `/tmp`.
