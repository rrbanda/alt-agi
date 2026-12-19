---
title: Deployment
description: alt-agi is source only; deployments are run from rrbanda/alt-infra.
---

# Deployment

alt-agi is **source code only**. Every deployment is defined and operated from the ops
repository rrbanda/alt-infra. These pages cover the parts that belong to the application: what
the image provides, the backup format and restore CLI, and the metrics and alert rules.

> [!WARNING]
> Never run more than one alt-agi process (or uvicorn worker) against a DuckDB file. Additional
> workers fail with a DuckDB `IOException`, because only one process can hold the file lock.

- [Production](production.md): where production lives, the commands the image provides to
  operations, and the runtime constraints.
- [Backup and restore](backup-restore.md): in-process `EXPORT DATABASE` backups, retention, and
  the `db-restore` CLI.
- [Monitoring](monitoring.md): metrics, freshness, the alert rules and their export.
