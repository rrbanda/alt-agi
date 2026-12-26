# alt-agi

**Evidence-backed intelligence for algorithmic trading strategies, with AI that has to prove itself.**

alt-agi tells a trading strategy what it should know before and during the session: the market
regime, the premarket movers, which symbols are untradable today, which catalysts are real, and which
candidates deserve full size. Every answer is a typed, schema-validated record that cites the data it
was built from and can be replayed exactly as it looked at any past instant.

A deterministic pipeline makes the decisions. An AI agent tier (Hermes) works after the close and on
demand. It reviews
those decisions, explains each trade and proposes strategy experiments. Deterministic code then
backtests the experiments and judges the results. Nothing the AI says reaches an order, and the
system measures whether the AI is adding value at all.

The person never calls this API to talk to the agent. They talk in Mattermost. `@pm` in
`#trading` explains the ALT-ORB-01 session the worker traded. `@coach` in a pot channel or a
direct message holds any other trader or investor to rules they wrote. `@quant` in `#lab` turns
an idea into a tested strategy. `@chief` in `#decisions` brings only what is waiting on them.
The journeys are [How a person actually uses it](docs/concepts/personas.md#how-a-person-actually-uses-it).
One of them was walked in the running office, through a swing pot and a rule check:
[One evening in Mattermost](docs/guides/mattermost-scenarios.md).
Machines that do call the API are listed in [Who calls alt-agi](docs/reference/integrations.md).

> [AGENTS.md](AGENTS.md) is the complete reference: every setting, endpoint, rule, migration and
> invariant, generated from the code. This README is the product overview.

---

## Why alt-agi

- **Fail-open, reduce-only.** If alt-agi is down, late or wrong, the strategy trades its baseline.
  Intelligence can skip a symbol or shrink a size. It never adds a trade or increases risk.
- **Deterministic decisions of record.** No LLM sits on the decision path. The worker consumes only
  records produced by the deterministic pipeline. alt-agi itself makes no direct LLM calls: all
  LLM work runs in the agent harness (Hermes) through alt-agi's typed MCP tools.
- **Auditable by construction.** Records are immutable, cite their source snapshots and carry
  server-assigned time. `known_at` reads return exactly what a consumer could have seen at that
  moment.
- **AI that must earn its place.** Agent output is grounded in a server-side evidence ledger, and
  every number it states must appear in that evidence. It is scored only on automatic signals:
  closed issues, experiment verdicts and forward-confirmed promotions.
- **Humans merge, machines measure.** Passing experiments become pull requests with a deterministic
  proof card. Nothing is auto-merged, and promoted changes are monitored and reverted if they turn out
  worse.

---

## Features

### Decision-grade intelligence (deterministic pipeline)

| Feature | What you get | Where |
|---|---|---|
| Premarket scan | Gappers with relative volume, from 08:00 ET, with a late re-scan from 09:15 | `GET /v1/premarket-scan` |
| Market regime | Direction, structure, volatility and tail scenarios, premarket and refreshed at the open | `MarketRegimeAssessment` |
| Event calendar | FOMC, CPI, PPI, NFP, GDP, PCE, OPEX / triple witching, early closes, earnings timing | `EventCalendar`, `GET /v1/market-data/event-calendar` |
| Eligibility | Per-symbol hard exclusions (halts, splits within 2 sessions, price, liquidity), with halts re-checked every 5 minutes | `EligibilityAssessment`, `GET /v1/market-data/eligibility` |
| Catalyst research | 8-K and news catalysts classified by deterministic keyword / 8-K item rules (LLM review is the agent's `catalyst-review`) | `CatalystAssessment` |
| Candidate ranking | `approved` / `doubtful` tiers with predicted return, still published (marked degraded) when an input fails | `CandidateRanking` |
| Intraday catalyst veto | SEC-filing veto on the order path: 8-K 4.02 / 1.03, S-1 / F-1 and NT filings veto. 424B prospectuses, 8-K 3.01 / 3.02 and Form 25 are observe-only. Skip-only, and a symbol that cannot be checked is not vetoed | `GET /v1/market-data/catalyst-vetoes` |
| Point-in-time reads | Any read replayed as of an instant, including supersession and quarantine | `known_at=` on intelligence, snapshot and scan reads |

### AI agent tier (post-close, off the order path)

| Feature | What you get | Where |
|---|---|---|
| Nightly schedule | Session debrief, regime review, catalyst review, pipeline audit and strategy optimization, 16:15–16:40 ET | `GET /v1/agent/status`, `GET /v1/agent/runs` |
| Explain my day | A plain-English reason for every entered or skipped trade, checked against the recorded outcome and P&L | `GET /v1/session/{date}/explanations` |
| Pipeline audit → issues | High-severity public defects filed automatically as GitHub issues by a host-side filer; alt-agi holds no GitHub token | `GET /v1/agent/findings` |
| Strategy Copilot | Turns a plain-English idea into at most 3 catalog-validated experiments | `POST /v1/copilot/requests` (`mode: "propose"`) |
| Operator Copilot | Answers an operator question from recorded data only, citing every record | `POST /v1/copilot/requests` (`mode: "ask"`) |
| Profile Copilot | Answers one question about the caller's own advisory pot | `POST /v1/copilot/requests` (`mode: "profile"`) |
| Value report | `COLLECTING` / `VALUE_SHOWN` / `NO_VALUE_YET`, from automatic signals only | `GET /v1/agent/value` |
| Learning (Hermes-native) | Hermes memory, background review and its own skills, auto-applied, in an account profile and a public-only profile; alt-agi keeps public outputs clean (account-profile runs count as non-public) and tracks tool failures | `GET /v1/agent/value` (`tool_failures`) |
| Engineer agent (Pi) | Human-gated PRs: a fix for each agent-finding issue a human labels `agent-fix`, and a public skill proposed for review. It never merges and it never calls alt-agi | PRs labelled `agent-pr` ([details](docs/concepts/agent-engineer.md)) |
| Typed MCP tools | 56 tools: no raw SQL, no generic HTTP, writes limited to advisory outputs and run registration | `/mcp` (streamable HTTP) |

### Experiment loop (agent proposes, deterministic code decides)

| Feature | What you get | Where |
|---|---|---|
| Parameter catalog | The backtestable parameters published by the alt-backend runner, with bounds and fidelity | `GET /v1/experiments/catalog` |
| Rigorous verdicts | Paired-by-day t-test, minimum trades, IS/OOS split, drawdown and Sharpe guards, and agreement across every fidelity corner | `GET /v1/experiments/{id}` |
| Replication | IMPROVED results re-run on a non-overlapping window, pinned to the same engine digest | experiment lifecycle |
| Proof cards | A deterministic evidence card per experiment, also rendered as a PR body | `GET /v1/experiments/{id}/proof` |
| Promotion and reversal | The promoter opens PRs and forward-monitors merged changes; a revert PR is opened if a change turns out worse | `GET /v1/experiments/{promotions,reversals}` |

### Measuring the AI levers

| Feature | What you get | Where |
|---|---|---|
| Lever registry | Every way alt-agi changes an entry, its bound, its observed mode, and a bootstrap verdict on whether it helps | `GET /v1/analytics/levers` |
| Intelligence-gate value | Does the approved / doubtful gate beat trading without it? | `GET /v1/analytics/intelligence-gate` |
| Skip-lever replays | Vetoed symbols measured through nightly counterfactual replays | `POST /v1/analytics/levers/skip-replays` |

### Data and analytics

| Feature | What you get | Where |
|---|---|---|
| Market-data proxies | 13 endpoints (daily / intraday bars, regime inputs, SEC filings, news (Marketaux, else a relevance-filtered Yahoo headline RSS fallback), ETF flow, gap scanner, sector breadth, earnings and economic calendars, event calendar, eligibility, catalyst vetoes), each reporting `data_errors` and `data_status`, so a provider failure is never mistaken for "no news" | `GET /v1/market-data/*` |
| Deterministic analytics | Market, ranking, portfolio, execution and performance metrics (win rate, expectancy, drawdown, Sortino, VaR, Calmar) | `POST /v1/analytics/*` |
| Snapshots | Observation records (candidates, executions, performance, trade outcomes, decisions) with provenance | `/v1/snapshots` |

### Operations

| Feature | What you get | Where |
|---|---|---|
| Kill switch | A persisted halt flag, restored at startup and audited; consumers treat any non-200 as halted | `/v1/risk/{status,halt,reinstate,halt-events}` |
| Dashboard API | A single-call session dashboard, history, a date picker and a live SSE stream | `/v1/session/{today,history,dates,stream}` |
| Freshness | Expected premarket records checked against their ET deadlines | `GET /v1/ops/freshness` |
| Ops alerts | Alertmanager and worker alerts stored and pushed to the UI | `GET /v1/ops/alerts`, SSE `ops_alert` |
| Metrics | Prometheus `altagi_*` metrics plus 23 alert rules | `/metrics`, [`deploy/alerts/alt-agi.rules.yml`](deploy/alerts/alt-agi.rules.yml) |
| Backups and retention | Daily `EXPORT DATABASE` backups. The daily retention purge runs only after a same-day backup and never deletes actual paper/live data | `/v1/db/{backup,backups,purge,stats}` |
| Audit trails | An append-only admin audit log and quarantine log | `GET /v1/audit/admin`, `/v1/quarantine/*` |

---

## How a strategy uses it

The worker reads alt-agi at fixed points around the open. Every read **fails open**, and the worker
never waits on alt-agi or reads agent output.

| Input | Endpoint | Effect on the worker |
|---|---|---|
| Premarket scan | `GET /v1/premarket-scan?session_date=` | Supplies the candidate universe |
| Eligibility | `GET /v1/intelligence?typed_output_type=EligibilityAssessment&...` | Hard exclusion (worker flag `ALTOGUARDA_ORB_ELIGIBILITY_EXCLUSIONS`) of halted, recently split, sub-$5 or illiquid symbols; halts re-checked every 5 min |
| Market regime | `GET /v1/intelligence?typed_output_type=MarketRegimeAssessment&...` | Size factors, credited only where they cut deeper than the strategy's own regime rule |
| Candidate ranking | `GET /v1/intelligence?typed_output_type=CandidateRanking&...` | In `active_paper`: doubtful entries trade ×0.5, and approved entries scale by predicted return within [0.8, 1.0]; a model-fallback haircut (×0.85) applies when the session is already busy. All levers are reduce-only and attributed per entry, with the kill switch `ALT_AGI_LEVERS_ENABLED` and per-lever `ALT_AGI_LEVERS_DISABLED` on the worker |
| Intraday catalyst veto | `GET /v1/market-data/catalyst-vetoes?symbols=` | Skip-only SEC-filing veto |
| Event calendar | `GET /v1/market-data/event-calendar?session_date=` | Logged only |
| Trade outcomes | `POST /v1/snapshots` (`TRADE_OUTCOME`) after the close | Feeds the debrief, the explanations, the gate value check and the lever registry |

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

One FastAPI process with an embedded DuckDB file on a named Podman volume and a single scheduler for
every background job. The code is layered: `contracts`, `services`, `storage/repos`, `adapters`,
`pipeline/skills`, `agent_tier`, then the `api` / `mcp_server` interfaces, and import-linter enforces
the boundaries. Hermes is the agent harness. alt-agi supplies the skills, the typed tools, the evidence
ledger and the verification.

## Security model

- **Scoped tokens.** `read` ⊆ `write` ⊆ `admin`, with an optional `environments` list (requests
  outside it get 403 `ENVIRONMENT_FORBIDDEN`). Tokens are configured as SHA-256 digests (or plaintext ≥ 16 chars) and compared in constant time. Production
  refuses to start without tokens, with placeholder tokens or with conflicting roles.
- **Deterministic producers.** Only these principals may write the operational records the worker
  consumes. Admin is no exception.
- **Agent principals.** Every write must cite the active run, contain advisory outputs only and be
  grounded in the run's evidence. Agent principals never write snapshots.
- **Role principals.** The experiment runner, promoter, issue filer and monitoring principals are
  each confined to an endpoint allowlist, whatever their scopes.
- **Trusted producers.** A leaked write token cannot inject a watchlist or forge the trade evidence
  behind a lever or gate verdict.
- **Paper data stays private.** Reads without an `environment` return public data only. Auto-filed
  issues and public proof cards never carry agent text from runs that read non-public data.

---

## Quickstart

```bash
git clone https://github.com/rrbanda/alt-agi.git && cd alt-agi
uv sync
ALT_AGI_ENVIRONMENT=test ALT_AGI_DB_PATH=:memory: uv run alt-agi serve
curl -s http://127.0.0.1:8090/health
# {"status":"ok","database":"ready","schema_version":26,...}
```

`test` mode skips auth and uses an in-memory database. Interactive API docs are at `/docs`, `/redoc`
and `/openapi.json` (96 paths, 102 operations; `ALT_AGI_DOCS_ENABLED`, which should be off on
internet-reachable hosts).

**Tests** (in-memory DuckDB and a fake Hermes gateway, no external services):

```bash
uv run pytest tests/unit tests/contract tests/integration tests/workflows tests/golden -q
```

**Quality gates.** Lint, format, mypy (0 errors), strict import boundaries, complexity and size caps,
golden API/MCP contracts and generated docs are all enforced in CI. The details and the scorecard are
in [docs/engineering/quality.md](docs/engineering/quality.md).

**Deployment.** This repository is source code only. Production is deployed from the separate ops
repository **rrbanda/alt-infra**, which pins provenance-verified image digests
(`ghcr.io/rrbanda/alt-agi`) and refuses to deploy during market hours. The image ships the
content alt-infra consumes: the Hermes profiles and skills (`python -m alt_agi export-hermes-config`),
the Prometheus rules (`export-alert-rules`) and the host-side issue filer (`export-issue-filer`).
For local development, rrbanda/alt-infra's `dev/alt-agi/` compose runs alt-agi from a source checkout or an image
(its `agent` profile adds Hermes). Run exactly **one** alt-agi process against a DuckDB file, and back
up with `POST /v1/db/backup`, never by copying the file.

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
| [Agent learning](docs/concepts/agent-learning.md) | Hermes-native memory and skills, scoped by profile |
| [Engineer agent](docs/concepts/agent-engineer.md) | Human-gated fix and skill-graduation PRs from a second Hermes instance |
| [Strategy and Operator Copilot](docs/concepts/strategy-copilot.md) | Natural-language experiment requests and operator questions |
| [Strategy integration](docs/guides/strategy-integration.md) | Wiring a strategy to alt-agi |
| [Dashboard integration](docs/guides/dashboard-integration.md) | SSE stream and session endpoints |
| [Pipeline setup](docs/guides/pipeline-setup.md) | Enabling the deterministic pipeline |
| [Skill development](docs/guides/skill-development.md) | Writing agent skills |
| [Configuration](docs/reference/configuration.md) | Environment variables |
| [Error codes](docs/reference/error-codes.md) | API error codes |
| [Deployment](https://github.com/rrbanda/alt-infra) | Runs from rrbanda/alt-infra (private): pinned images, deploy, host jobs, monitoring wiring |
| [Monitoring](docs/reference/metrics-and-alerts.md) | Metrics and alert rules |
| [Integrations](docs/reference/integrations.md) | Who calls alt-agi, which product persona each door serves, and what it runs by itself |
| [Off-session curl](docs/guides/off-session-curl.md) | What a curl can exercise while the market is closed |
| [Hermes endpoint curls](docs/guides/hermes-endpoint-curl.md) | Recorded responses from the routes that call Hermes |
| [One evening in Mattermost](docs/guides/mattermost-scenarios.md) | The swing-pot journey that was walked, from the menu through a 15% breach |
| [Backup and restore](docs/reference/backup-and-restore.md) | `EXPORT DATABASE` backups, offline restore |
| [Engineering quality](docs/engineering/quality.md) | Standards, gates and scorecard |

## License

MIT, see [LICENSE](LICENSE).
