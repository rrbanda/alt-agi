# Production Deployment

This guide covers deploying alt-agi in production with Podman Compose, TLS termination, and persistent DuckDB storage.

---

## Prerequisites

- Podman ≥ 4.0 (or Docker ≥ 24.0)
- Podman Compose or Docker Compose v2
- A reverse proxy for TLS: Caddy (recommended) or nginx
- A named volume for DuckDB persistence

---

## 1. Create the persistent volume

DuckDB is embedded — the database is a single file. It must live on a named volume that survives container restarts:

```bash
podman volume create alt-agi-data
```

Verify: `podman volume inspect alt-agi-data`

---

## 2. Configure the environment

Create a `.env` file. **Never commit this file to git.**

```bash
cat > .env << 'EOF'
ALT_AGI_ENVIRONMENT=production
ALT_AGI_API_TOKEN=<output of: openssl rand -hex 32>
ALT_AGI_DB_PATH=/data/intelligence.duckdb
ALT_AGI_CORS_ORIGINS=https://dashboard.your-domain.com
ALT_AGI_LOG_LEVEL=INFO
ALT_AGI_API_URL=https://agi.your-domain.com
ALT_AGI_SEC_EDGAR_USER_AGENT=YourApp contact@example.com
EOF
```

Add `.env` to `.gitignore`:

```bash
echo ".env" >> .gitignore
```

---

## 3. Start the service

```bash
podman compose -f compose.dev.yaml up -d alt-agi
```

Or using the production compose file:

```bash
podman compose up -d alt-agi hermes   # agent tier is mandatory in production
```

Verify it started:

```bash
curl http://localhost:8090/health
# → {"status":"ok","database":"ready","schema_version":17,"contract_version":"v1","db_engine":"duckdb","agent_tier":{"required":true,"configured":true,"gateway_up":true,...}}
```

---

## 4. TLS with Caddy

Caddy handles automatic TLS certificate provisioning via Let's Encrypt.

**Caddyfile:**

```
agi.your-domain.com {
    reverse_proxy localhost:8090
    
    # Forward the real client IP for rate limiting
    header_up X-Real-IP {remote_host}
    
    # Security headers
    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Frame-Options DENY
        X-Content-Type-Options nosniff
    }
}
```

Start Caddy: `caddy run --config Caddyfile`

**Alternative: nginx snippet:**

```nginx
server {
    listen 443 ssl;
    server_name agi.your-domain.com;
    
    ssl_certificate /etc/letsencrypt/live/agi.your-domain.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/agi.your-domain.com/privkey.pem;
    
    location / {
        proxy_pass http://127.0.0.1:8090;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        
        # SSE requires buffering off
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 86400s;
    }
}
```

---

## 5. Health checks

| Endpoint | Auth | What it checks | Use for |
|---|---|---|---|
| `GET /health` | none | `SELECT 1` on DuckDB, capped at 2 s (`status: degraded` if the writer thread is busy) | Liveness probe / container healthcheck |
| `GET /health/trading-ready` | read scope | DB, pipeline state, today's (US/Eastern) CANDIDATES snapshot and CandidateRanking | Readiness dashboards, pre-open checks |
| `GET /metrics` | read scope (or none with `ALT_AGI_METRICS_PUBLIC=true`) | Prometheus metrics | Scraper |

`/health` is the only endpoint that is always unauthenticated. It returns no data.

---

## 6. DuckDB WAL checkpoint

DuckDB writes to a Write-Ahead Log (WAL) file. For clean backups and to reclaim WAL space:

```bash
curl -X POST http://localhost:8090/v1/db/checkpoint \
  -H "Authorization: Bearer $ALT_AGI_API_TOKEN"
```

Run this:
- Before taking a file backup
- If the WAL file grows large (DuckDB auto-checkpoints but calling explicitly guarantees a clean state)
- As part of a nightly maintenance cron

---

## 7. Backup strategy

Do not copy the live `.duckdb` file. Use the in-process backup
(`POST /v1/db/backup`, which also runs daily after the close by default) and the
offline restore procedure in [Backup and restore](backup-restore.md).

---

## 8. Critical: single-process constraint

**Never run more than one uvicorn worker against the same DuckDB file.**

DuckDB uses OS file locking. A second process attempting to open the same `.duckdb` file will raise a `DuckDB IOException` and fail to start.

```bash
# CORRECT
uvicorn alt_agi.main:app --workers 1 --host 0.0.0.0 --port 8090

# WRONG — second worker fails with IOException
uvicorn alt_agi.main:app --workers 4 --host 0.0.0.0 --port 8090
```

For horizontal scaling: run multiple instances with separate DuckDB volumes (each instance is independent). Don't share a single DuckDB file across instances.

---

## 9. Upgrade procedure

alt-agi uses Alembic-style schema migrations that run automatically on startup.

```bash
# 1. Pull the new image
podman pull ghcr.io/rrbanda/alt-agi:latest

# 2. Stop the current container (DuckDB file is on the named volume, not in the container)
podman compose down alt-agi

# 3. Start the new container — schema migrations run automatically
podman compose up -d alt-agi

# 4. Verify health
curl http://localhost:8090/health
```

Downgrades are not supported. If a downgrade is needed, restore from a backup taken before the upgrade.

### Rollback note — schema migrations 9–12 (agent tier)

Production runs schema 8 today. The agent-tier release moves the DuckDB schema to
version **12** (9 `agent_evidence`, 10 `agent_findings`, 11 snapshot `session_date`
backfill from payloads (TRADE_OUTCOME / EXECUTIONS / PERFORMANCE only) +
`agent_runs.outcome`, 12 `agent_findings` rebuilt with environment + dedupe key). An older
build refuses to start on a newer file ("database schema_version 12 is newer than this
code"; `/health` never comes up), so rolling back the image alone does not work —
**rollback = restore the pre-deploy backup with the old image.**

1. **Before deploying**, take a backup with the running (old) build:
   `curl -X POST -H "Authorization: Bearer $ADMIN_TOKEN" http://127.0.0.1:8090/v1/db/backup`
   and note the backup directory it returns.
2. Deploy the new image; migrations 9–12 run at startup.
3. **To roll back**, stop alt-agi, restore the pre-deploy backup into a new file with the
   **old** image (`python -m alt_agi.cli db-restore`, see
   [Backup and restore](backup-restore.md#restore-procedure-offline)), swap the files and start
   the old image. Records and evidence written after the backup are lost; take a second
   backup with the new build first if you need them for audit.
4. Do **not** hand-edit `metadata.schema_version` to make an old build start — the v12 file
   has tables and data the old code does not know about. Only consider it if restoring is
   impossible, and then only after a full copy of the file has been taken offline.

---

## 10. Data lifecycle management

Prevent unbounded database growth with the purge endpoint:

```bash
# Preview what would be purged (dry_run=true is the default)
curl "http://localhost:8090/v1/db/purge?dry_run=true" \
  -X POST \
  -H "Authorization: Bearer $ALT_AGI_API_TOKEN"

# Execute the purge (after reviewing the preview)
curl "http://localhost:8090/v1/db/purge?dry_run=false" \
  -X POST \
  -H "Authorization: Bearer $ALT_AGI_API_TOKEN"
```

Retention windows are configurable — see [Configuration reference](../reference/configuration.md#data-retention).

Run purge as a scheduled job (e.g., weekly cron) to keep table sizes below `DB_ALERT_ROW_THRESHOLD`.
