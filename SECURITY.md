# Security

## Responsible disclosure

If you find a security vulnerability in alt-agi, **do not open a public GitHub issue,
discussion or pull request.** Report it privately instead:

1. Use GitHub's private vulnerability reporting: open the repository's **Security** tab,
   then **Report a vulnerability**. Only the maintainers see the report.
2. If that is not available to you, contact the maintainer directly through their GitHub
   profile and ask for a private channel. Do not include exploit details in public places.

Maintainers will acknowledge the report within **48 hours** and give a timeline for a fix.
Reporters are credited in the release notes unless they prefer to stay anonymous.

We ask that you:
- Give us reasonable time to fix the issue before public disclosure
- Do not exploit the vulnerability against production systems

---

## Authentication and authorization model

| Property | Current state |
|---|---|
| Mechanism | Bearer token in the `Authorization` header |
| Token config | `ALT_AGI_API_TOKENS`: JSON list of `{name, token_sha256 \| token, scopes, environments?}`. Storing SHA-256 digests is recommended; `environments` (e.g. `["paper"]`) restricts which account environments a principal may read/write |
| Scopes | `read` < `write` < `admin` (nested) |
| Legacy | `ALT_AGI_API_TOKEN` still works as a single full-access (admin) token. **Deprecated**: a warning is logged at startup |
| Comparison | SHA-256 of the presented token, compared with `hmac.compare_digest` against every configured digest |
| Principal | The token's `name`. It is attached to `request.state.principal` and recorded as the actor in audit trails |
| Unauthenticated | Only `GET /health`. `/metrics` is unauthenticated only if `ALT_AGI_METRICS_PUBLIC=true`. `/docs`, `/redoc` and `/openapi.json` are served only if `ALT_AGI_DOCS_ENABLED=true` (the default) |
| Test mode | When `ALT_AGI_ENVIRONMENT` is `test` or `fixture`, auth is skipped |

**Endpoint → scope policy** (defined in one place, `alt_agi/api/auth.py::required_scope`):

| Scope | Endpoints |
|---|---|
| `read` | Every `GET`, plus `POST /v1/analytics/*`. Analytics endpoints only compute over the request body: nothing is persisted and there are no side effects |
| `write` | `POST /v1/intelligence`, `/v1/snapshots`, `/v1/experiments[/{id}/results]` |
| `admin` | `POST /v1/db/{purge,checkpoint,backup}`, `/v1/quarantine/*`, `/v1/pipeline/trigger`, `/v1/risk/{halt,reinstate}`, `/v1/import/*`, `GET /v1/audit/admin`, `GET /v1/db/backups` |

**Audit trails** (DuckDB tables, append-only, never purged):
- `admin_audit_log`: every admin-scope request, allowed or denied, with the actor, method, path, query and body params, status, request ID and client IP. Read it with `GET /v1/audit/admin`
- `risk_halt_events`: every kill-switch HALT and REINSTATE, with the authenticated actor. Read it with `GET /v1/risk/halt-events`

**Kill switch:** the halt state is persisted and restored at startup, so a halted
system stays halted across restarts. If the state cannot be read, `GET /v1/risk/status`
returns `503`. Consumers must treat any non-200 response as HALTED.

**Startup refusal (production):** alt-agi will not start if no token is configured,
if a known default or placeholder token is in use (for example `altagi-dev-token`),
or if `ALT_AGI_CORS_ORIGINS` contains `*`. Invalid `ALT_AGI_API_TOKENS` JSON stops
startup in every environment.

**Upstream protection:** each principal has a rate limit on `/v1/market-data/*` and
on the GARCH performance analytics endpoint. The limits are configurable and can be
switched off with `ALT_AGI_RATE_LIMIT_ENABLED=false`.

**Request IDs:** a client-supplied `X-Request-ID` is echoed and logged only if it
matches `[A-Za-z0-9._:-]{1,64}`. Any other value is replaced with a generated ID.

---

## Production hardening checklist

Before exposing alt-agi to a network:

**Authentication**

- [ ] Configure `ALT_AGI_API_TOKENS` with one entry per consumer and the least scope it needs: ORB worker and dashboard `read`, agent and pipeline `write`, operator `admin`. Store `token_sha256`, not plaintext
- [ ] Remove the legacy `ALT_AGI_API_TOKEN` once every consumer has its own token
- [ ] Set `ALT_AGI_ENVIRONMENT=production` to turn on the startup refusals above
- [ ] Rotate a token by adding the new entry, restarting, moving the consumer over, then removing the old entry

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
| Token changes need a restart | Rotation means add new entry → restart → migrate → remove old entry | Hot reload of the token file |
| Reads are not audited per consumer | Only admin actions are recorded; reads go to the structured access log only | Optional read-audit sampling |
| Audit tables are append-only by convention | No code path updates or deletes them, but someone with direct file access could | Periodic off-host export of backups |
| Rate limits are in memory | Counters reset on restart (acceptable for upstream protection) | None planned |
| DuckDB single-writer | Cannot scale horizontally; one uvicorn worker only | Alternative backend (Postgres) is a future option |
