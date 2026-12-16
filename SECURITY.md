# Security

## Responsible disclosure

If you discover a security vulnerability in alt-agi, please **do not open a public GitHub issue**. Instead:

1. Open a GitHub issue with the title prefix `[SECURITY]` — this signals to maintainers that it is sensitive
2. Alternatively, contact the maintainer directly via GitHub

Maintainers will acknowledge within **48 hours** and provide a timeline for a fix. We will credit reporters in the release notes unless you prefer to remain anonymous.

We ask that you:
- Give us reasonable time to fix the issue before public disclosure
- Do not exploit the vulnerability against production systems

---

## Current authentication model

alt-agi uses a single static Bearer token (`ALT_AGI_API_TOKEN`) that gates all endpoints equally.

| Property | Current state |
|---|---|
| Auth mechanism | Static Bearer token in `Authorization` header |
| Token scope | Single scope — all endpoints, all operations |
| Token rotation | Requires service restart |
| Per-consumer isolation | Not available — all consumers share one token |
| Audit logging | None — reads and writes are not logged per-consumer |

This is intentional for the initial release. RBAC (scoped tokens for read-only dashboards vs write-capable agents) is on the roadmap.

---

## Production hardening checklist

Before exposing alt-agi to a network:

**Authentication**

- [ ] Set `ALT_AGI_API_TOKEN` to a strong random value (at least 32 bytes, base64-encoded)
- [ ] Set `ALT_AGI_ENVIRONMENT=production` — this enforces auth even when the token is set
- [ ] Never use an empty `ALT_AGI_API_TOKEN` in production

**Network**

- [ ] Restrict `ALT_AGI_CORS_ORIGINS` to your specific dashboard origin(s) — never leave it as `*` with token-authenticated browser sessions
- [ ] Run behind a TLS-terminating reverse proxy; never expose port 8090 directly on the internet

**TLS with Caddy (simplest)**

```
# Caddyfile
intelligence.yourdomain.com {
    reverse_proxy localhost:8090
}
```

**TLS with nginx**

```nginx
server {
    listen 443 ssl;
    server_name intelligence.yourdomain.com;
    ssl_certificate /etc/ssl/certs/your-cert.pem;
    ssl_certificate_key /etc/ssl/private/your-key.pem;
    location / {
        proxy_pass http://localhost:8090;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
```

**Database**

- [ ] Mount `ALT_AGI_DB_PATH` on a persistent, backed-up volume — DuckDB is a single file; losing it loses all intelligence history
- [ ] Run `POST /v1/db/checkpoint` after each trading session to ensure the WAL is flushed

**Process**

- [ ] Run only one uvicorn worker (`--workers 1`) — DuckDB file locking prevents multiple processes from opening the same file; additional workers crash on startup with a DuckDB IOException
- [ ] Set `ALT_AGI_LOG_LEVEL=INFO` or `WARNING` in production — `DEBUG` logs sensitive request bodies

**Pipeline**

- [ ] Do not set `PIPELINE_ENABLED=true` in `active_paper` mode until `shadow` mode has validated pipeline output for at least 20 sessions

---

## Known limitations

| Limitation | Impact | Planned mitigation |
|---|---|---|
| Single static token | All consumers share one credential; a leaked token grants full access | Scoped tokens (RBAC) on roadmap |
| No per-consumer audit log | Cannot determine which consumer read which record | Access log table on roadmap |
| No token rotation without restart | Token rotation requires a service restart | Token rotation endpoint on roadmap |
| CORS `*` default (now changed) | Was `*` prior to v0.3.0; now defaults to empty (block all cross-origin) | Closed |
| No rate limiting on read endpoints by default | A runaway consumer can degrade the service | Rate limiting added in v0.3.0 for analytics endpoints |
| DuckDB single-writer | Cannot scale horizontally; one uvicorn worker only | Alternative backend (Postgres) is a future option |
