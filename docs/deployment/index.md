---
title: Deployment
description: Deploy and operate alt-agi in production.
---

# Deployment

Deploy and operate alt-agi in production. The critical constraint: DuckDB's single-writer model means only one alt-agi process can open the database file at a time — never run multiple workers against the same file.

> [!WARNING]
> Never run `uvicorn` with `--workers > 1`. Additional workers will fail with a DuckDB `IOException` on startup because only one process can hold the DuckDB file lock.

---

### [Production Deployment](production.md)

A 10-step operational runbook: create the persistent volume, write your `.env`, start with Podman Compose, configure TLS termination with Caddy or nginx, verify health endpoints, run WAL checkpoints, back up the database file, enforce the single-process constraint, and upgrade by pulling a new image.

**Use this for:** Initial production deployment or operational reference.

---

### [Backup and restore](backup-restore.md)

In-process `EXPORT DATABASE` backups (on demand, plus daily after the close), retention, and the offline restore + verification procedure.

**Use this for:** Disaster recovery, pre-upgrade backups.

---

### [Monitoring](monitoring.md)

Prometheus scrape config, available metrics from `prometheus-fastapi-instrumentator`, Grafana dashboard panel descriptions (request rate, P95 latency, pipeline run duration, table row counts), alerting rules for `AltAgiDown` / `HighErrorRate` / `HighLatency`, and Loki/Promtail configuration for JSON structured log aggregation.

**Use this for:** Wiring alt-agi into an existing Prometheus + Grafana + Loki observability stack.
