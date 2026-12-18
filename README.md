# alt-agi

Typed, evidence-backed, point-in-time intelligence for algorithmic trading strategies.

alt-agi is a FastAPI service with an embedded DuckDB store. It publishes schema-validated
intelligence records (market regime, premarket scan, event calendar, eligibility, catalysts,
candidate ranking). Every record cites the source snapshots it was built from and carries
server-assigned transaction time, so `known_at` reads return what a consumer could have seen at
that instant. Strategy and environment (paper / live) are runtime scope parameters. Today the
consumer is the ALT-ORB-01 opening-range-breakout **paper** worker in alt-backend.

**What it is not:** a trading engine, broker client or scheduler. alt-agi never submits orders
and never changes the strategy itself. A passing experiment ends as an *open* alt-backend pull
request that a human merges.

> [AGENTS.md](AGENTS.md) is the detailed reference: every setting, endpoint, rule, migration and
> invariant. This README is the overview.

---

## How a strategy uses it

The worker reads alt-agi at fixed points around the open. Every read **fails open**: if a record is
unavailable, missing, stale, malformed or non-deterministic, the worker trades its baseline.
Intelligence can only **reduce** risk (skip a symbol or shrink a size). It never adds a symbol or
increases a size, and the worker never waits on alt-agi or reads agent output.

| Input | Endpoint | Effect on the worker |
|---|---|---|
| Premarket scan | `GET /v1/premarket-scan?session_date=` | Supplies the candidate universe (`candidates[]`) |
| Eligibility | `GET /v1/intelligence?typed_output_type=EligibilityAssessment&...` | Hard exclusion of HALTED, split within 2 sessions, price < $5 or illiquid symbols; halts re-checked every 5 min |
| Market regime | `GET /v1/intelligence?typed_output_type=MarketRegimeAssessment&...` | Size factors, credited only where they cut deeper than the strategy's own regime rule |
| Candidate ranking | `GET /v1/intelligence?typed_output_type=CandidateRanking&...` | `approved` / `doubtful` tiers. In `active_paper` (alt-backend levers, reduce-only, on by default since alt-backend #76): doubtful entries trade ×0.5; approved entries scale by predicted return, clamped to [0.8, 1.0]. Kill switch `ALT_AGI_LEVERS_ENABLED`, per-lever `ALT_AGI_LEVERS_DISABLED`; every lever's effect is attributed per entry |
| Event calendar | `GET /v1/market-data/event-calendar?session_date=` | Log-only (FOMC, CPI, earnings timing, early closes) |
| Intraday catalyst veto | `GET /v1/market-data/catalyst-vetoes?symbols=` | **On the order path.** Deterministic SEC-filing check: 8-K items 4.02 / 1.03 (3.02 observe-only), S-1 / F-1, NT filings. Skip-only; a symbol that cannot be checked is not vetoed |
| Trade outcomes | `POST /v1/snapshots` (`TRADE_OUTCOME`) after the close | Feeds the debrief, the gate value check and the lever registry |

Only records with `model_id == "deterministic"` are consumed. Worker modes (`disabled`, `shadow`,
`active_paper`) are set on the alt-backend side and are paper only.

---

## Architecture at a glance

```
            alt-backend (ORB worker, runner, promoter)
              │ reads (fail open)        ▲ TRADE_OUTCOME, catalog, results
              ▼                          │
  ┌───────────────────────── alt-agi :8090 ─────────────────────────┐
  │ deterministic pipeline ──▶ intelligence (DuckDB, point-in-time)  │
  │ experiment loop · copilots · value reports · ops alerts · SSE     │
  │ /mcp (typed tools) ◀──────────────┐                               │
  └───────────────────────────────────┼───────────────────────────────┘
                                      │ MCP streamable HTTP, own token
                           Hermes agent gateway (:8642, post-close only)
```

**Deterministic pipeline (decision of record).** No LLM on the decision path. On NYSE trading days
it publishes the premarket scan, regime and event calendar between 08:00 and 09:28 ET, eligibility
from 09:15 ET, and the catalyst and ranking chain for each trusted CANDIDATES snapshot from 09:35 ET.
Halt status is re-checked every 5 minutes until the close. If an input fails, the ranking still
publishes, marked degraded.

**Agent tier (mandatory, off the order path).** Hermes reaches alt-agi only through the typed tools
of alt-agi's own MCP server (22 tools, no raw SQL, no generic HTTP). It uses a write-scoped
principal and can publish only advisory outputs. The default post-close schedule is
`session-debrief@16:15`, `regime-review@16:20`, `catalyst-review@16:25`, `pipeline-audit@16:30`,
`strategy-optimization@16:40` ET. A run counts as verified only when it completed and produced a
record of the expected kind. That record must cite evidence from the run's own server-side ledger,
and every number it states must appear in that evidence.

Pipeline-audit defects become GitHub issues automatically, but only for public-environment findings.
A host-side filer creates the issues; alt-agi holds no GitHub token. `GET /v1/agent/value` reports
`COLLECTING` / `VALUE_SHOWN` / `NO_VALUE_YET`, using only automatic signals: issue closures,
experiment verdicts, and forward-confirmed or reverted promotions.

**Measuring the AI levers.** `GET /v1/analytics/levers` lists every way alt-agi influences an entry
and gives each lever a bootstrap verdict. `GET /v1/analytics/intelligence-gate` does the same for the
tier gate. Vetoed symbols are never traded, so skip levers are measured from nightly counterfactual
replays instead. The alt-backend runner posts these to `POST /v1/analytics/levers/skip-replays`, they
are stored as `SKIP_REPLAY` snapshots, and the verdict is marked `value_source=replay`.

**Experiment loop.** The agent proposes and deterministic code decides. The alt-backend runner
publishes the parameter catalog. A variant is run across fidelity corners, and a verdict counts only
when every corner agrees. An IMPROVED result is replicated on a non-overlapping window, pinned to the
same engine digest. Promotable experiments become alt-backend PRs with a proof card
(`GET /v1/experiments/{id}/proof`). Promoted changes are monitored forward, and a revert PR is
opened if they turn out worse. Nothing is ever auto-merged.

**Copilots.** `POST /v1/copilot/requests` with `mode: "propose"` (Strategy Copilot) turns a
plain-English idea into at most 3 catalog-validated experiments. `mode: "ask"` (Operator Copilot)
answers an operator question from recorded data only, citing every record. It is read-only and
cannot create experiments.

**Monitoring.** Prometheus `altagi_*` metrics at `/metrics`, with 24 alert rules in
[`deploy/alerts/alt-agi.rules.yml`](deploy/alerts/alt-agi.rules.yml). Alertmanager posts to
`/v1/ops/alerts/webhook`. The UI reads `GET /v1/ops/alerts` and the `ops_alert` events on
`GET /v1/session/stream` (SSE). `GET /v1/ops/freshness` checks the expected premarket records
against their ET deadlines.

---

## Security model

- **Scoped tokens.** `ALT_AGI_API_TOKENS` entries carry `read` ⊆ `write` ⊆ `admin` scopes and an
  optional `environments` list. Requests outside that list get 403 `ENVIRONMENT_FORBIDDEN`.
  `/health` is the only always-unauthenticated endpoint, and production refuses to start without
  tokens.
- **Deterministic producers.** Only these principals may claim `model_id=deterministic` or write the
  operational records the worker consumes. Admin is no exception.
- **Agent principals.** Every write must cite the active agent run and contain advisory outputs only.
  Agent principals never write snapshots.
- **Role principals.** The experiment runner, promoter, issue filer and monitoring principals are
  each confined to an endpoint allowlist, whatever their scopes.
- **Trusted candidate producers.** The pipeline ranks only CANDIDATES snapshots from trusted
  producers, so a leaked write token cannot inject a watchlist.
- **Paper data stays private.** Reads without an `environment` return only `PUBLIC_OBSERVATION`.
  Auto-filed issues and public proof cards never carry agent text from runs that read non-public
  data.

---

## Quickstart

```bash
git clone https://github.com/rrbanda/alt-agi.git && cd alt-agi
uv sync
ALT_AGI_ENVIRONMENT=test ALT_AGI_DB_PATH=:memory: uv run alt-agi serve
curl -s http://127.0.0.1:8090/health
# {"status":"ok","database":"ready","schema_version":18,...}
```

`test` mode skips auth and uses an in-memory database. Interactive API docs are at `/docs`,
`/redoc` and `/openapi.json` (93 paths, 99 operations). They are controlled by
`ALT_AGI_DOCS_ENABLED` and should be off on production and internet-reachable hosts, so use the
running service's OpenAPI spec locally. The agent's `/mcp` endpoint is not in the OpenAPI spec.

**Tests** (in-memory DuckDB and a fake Hermes gateway, no external services):

```bash
uv run pytest tests/unit tests/contract tests/integration tests/workflows tests/eval -q
# 1628 passed
```

**Deployment.** Production is deployed from alt-backend's Ansible playbook `ansible/deploy.yml`,
which uses pinned, provenance-verified image digests and refuses to deploy during market hours. For
a local stack, run `podman compose -f compose.dev.yaml up -d` (`--profile agent` adds Hermes). Run
exactly **one** alt-agi process (`--workers 1`) against a DuckDB file. Never copy the live
`.duckdb` file; use `POST /v1/db/backup`.

---

## Documentation

| | |
|---|---|
| [AGENTS.md](AGENTS.md) | Full system reference (start here before changing code) |
| [Quickstart](docs/quickstart.md) | First records published with curl |
| [Architecture](docs/concepts/architecture.md) | Tiers, trading-day timeline, DuckDB constraints |
| [Intelligence lifecycle](docs/concepts/intelligence-lifecycle.md) | Publish, supersede, expire, purge |
| [Typed outputs](docs/concepts/typed-outputs.md) | Output models and fields |
| [Source isolation](docs/concepts/source-isolation.md) | Paper, live and public separation |
| [Experiment loop](docs/concepts/experiment-loop.md) | Catalog, verdicts, replication, promotion, reversal |
| [Agent value](docs/concepts/agent-value.md) | How the agent tier must prove value |
| [Strategy Copilot](docs/concepts/strategy-copilot.md) | Natural-language experiment requests |
| [Extractors](docs/concepts/extractors.md) | LLM extractors as shadow features |
| [Strategy integration](docs/guides/strategy-integration.md) | Wiring a strategy to alt-agi |
| [Dashboard integration](docs/guides/dashboard-integration.md) | SSE stream and session endpoints |
| [Pipeline setup](docs/guides/pipeline-setup.md) | Enabling the deterministic pipeline |
| [Skill development](docs/guides/skill-development.md) | Writing agent skills |
| [Configuration](docs/reference/configuration.md) | Environment variables |
| [Error codes](docs/reference/error-codes.md) | API error codes |
| [Production](docs/deployment/production.md) | Production deployment |
| [Monitoring](docs/deployment/monitoring.md) | Metrics and alert rules |
| [Backup and restore](docs/deployment/backup-restore.md) | `EXPORT DATABASE` backups, offline restore |

## License

MIT, see [LICENSE](LICENSE).
