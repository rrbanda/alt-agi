# alt-agi

**A record of what a trader or investor decided, checked against facts, with one strategy that can trade.**

A person uses alt-agi in Mattermost. They do not call this API. Hermes does. alt-agi never places, cancels, or sizes an order. The only strategy that submits orders is ALT-ORB-01, and [alt-backend](https://github.com/rrbanda/alt-backend) owns that worker. Every other approach is advisory: the person clicks in their own brokerage, and alt-agi holds them to rules they wrote.

Two consumers:

- **A person**, in a channel or a direct message. They ask, approve a card, or say what they already did.
- **alt-backend**, which reads the deterministic gate before the open and posts fills after the close. Those reads fail open. The worker never reads the agent's advice.

> [AGENTS.md](AGENTS.md) is the complete reference for someone changing the code. This page is the product: the journeys, then the features, then the machine catalog.

---

## Use journeys

The map of who speaks where is [How a person actually uses it](docs/concepts/personas.md#how-a-person-actually-uses-it). One evening of that map was walked and written down: [One evening in Mattermost](docs/guides/mattermost-scenarios.md).

| They are trying to | Where they talk | Who answers | What they leave with |
|---|---|---|---|
| Know what is waiting on them | `#decisions`, or a DM with `@chief` | `@chief` | The morning brief and the evening wrap. A quiet office stays silent. `@chief` never changes a rule or a trade |
| Understand the strategy that trades for them | `#trading` | `@pm` | A plain-English account of the session: regime, ranking, fills, and what was skipped. A write waits for approval in the thread |
| See the public research behind that day | `#research` | `@analyst` | Posts only. Premarket check, regime review, catalyst review. They do not chat with `@analyst` |
| Run their own money | `#pot-<label>`, or a DM with `@coach` | `@coach` | One advisory pot for every approach on the menu. The interview, the rules in their words, a check before they click, and a journal of what they did or declined. `@coach` does not say buy, sell, or how much |
| Turn an idea into a tested strategy | `#lab` | `@quant`, with `@analyst` researching behind it | Questions until the idea is precise, an honest research note, a spec they approve, then a verdict. Nothing in `#lab` places an order |
| Ask one plain-English question and decide themselves | the same thread | profile copilot for a pot, operator copilot for ALT-ORB-01 | An answer from recorded data, with every number cited. Read-only. The chat they type in today runs `@coach`'s chat action; the copilot is the separate request `POST /v1/copilot/requests` |

The approaches on `@coach`'s menu share that one voice. The template sets the language and when it speaks: a day trader can be checked before the open; a swing trader is re-checked when the book changes; an allocator is reviewed on a longer clock. A clean check is silence. ALT-ORB-01 is not one of those pots. Its day is `#trading`.

What a walked journey looks like, from the evening of 25 December 2026: ask `@coach` for the menu, state a swing pot in your own words, approve the card, journal a decline, record the cash, and ask for a check before a buy. The check quotes the rule and leaves the decision with you. The full transcript of what was stored is the guide linked above.

---

## What the product does

| For | Feature | What it is |
|---|---|---|
| The person | Advisory pot | Rules, a plan, and a book they report. A card shows old → new and runs only after they approve it |
| The person | Check before a click | Their rules on the book as it would be after a trade they are considering. Facts are fetched. Nothing is stored |
| The person | Journal | A decision or a note in their words, written at once, undoable within 24 hours |
| The person | Office | `@chief`, `@pm`, `@analyst`, `@coach`, `@quant`, `@product`. Each has skills and a channel. Unasked reviews go to the pot's own channel once that channel is recorded |
| alt-backend | The gate | Premarket scan, regime, eligibility, catalyst vetoes, and an approved / doubtful ranking. Reduce-only. Fail open |
| alt-backend | After the close | Fills and outcomes come back as snapshots. The debrief, the levers, and the gate-value check read those |
| Both | Experiments | An agent may propose a parameter change. Deterministic code verdicts it. A person merges the pull request, or nothing changes |
| Both | Proof it helps | Agent value and the intelligence gate stay `COLLECTING` until there is enough evidence. The screen does not invent a win |

The machine catalog below is how those features are stored and read. A person does not call these routes.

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

## Machine catalog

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

## Where the agent is useful

The deterministic pipeline is the decision of record. The worker reads only those records, and it fails open. The agent never sits on that path. Its usefulness is everything a person cannot see by staring at a ranking:

- **Explain.** After the close, `@pm` says what the session did, in plain English, from the fills and the gate. Every number has to appear in the evidence of that run.
- **Check.** Before the person clicks in their own brokerage, `@coach` runs their rules on the book as it would be after the trade and shows what would get worse. The decision stays theirs.
- **Propose.** `@quant` turns an idea into one catalog-bounded experiment. Deterministic code verdicts it. A person merges the pull request, or the strategy does not change.
- **Audit.** The public skills compare the morning records with public data and file a defect when they disagree. A host-side filer opens the GitHub issue. alt-agi holds no GitHub token.
- **Prove.** Agent value and the intelligence gate stay `COLLECTING` until the evidence is enough. A quiet office is a successful day, not a missing one.

Hermes owns when this runs: cron after the close, a webhook when a domain alert fires, and a reply when the person speaks. alt-agi owns the skills, the 56 typed tools, the evidence ledger, and the check that the run published the kind it was supposed to publish.

```mermaid
flowchart TB
  subgraph people [Person]
    person[Asks, approves a card, or journals what they did]
  end

  subgraph office [Hermes office, advisory]
    chief["@chief — what is waiting"]
    pm["@pm — explain the session"]
    coach["@coach — rules and the check"]
    quant["@quant — one experiment"]
    analyst["@analyst — public research, posts only"]
  end

  subgraph agi [alt-agi]
    mcp[Typed MCP tools and evidence ledger]
    advice[Advisory records]
    gate[Deterministic gate]
    verdict[Experiment verdict and proof card]
  end

  subgraph execution [Orders]
    worker[ALT-ORB-01 worker]
    orbOrder[alt-backend order]
    ownClick[The person's own brokerage click]
  end

  person --> chief
  person --> pm
  person --> coach
  person --> quant
  analyst --> person
  chief --> mcp
  pm --> mcp
  coach --> mcp
  quant --> mcp
  analyst --> mcp
  mcp --> advice
  advice --> person
  gate --> worker
  worker --> orbOrder
  worker -->|fills after the close| gate
  quant --> verdict
  verdict -->|a person merges the PR| worker
  person --> ownClick
```

The arrow into the worker from the gate is the only one that can change a live decision, and it can only shrink or skip. The arrow from a verdict reaches the worker only after a human merges. `@coach`'s check ends at the person, who clicks in their own brokerage.

One FastAPI process with an embedded DuckDB file on a named Podman volume and a single scheduler for every background job. The code is layered: `contracts`, `services`, `storage/repos`, `adapters`, `pipeline/skills`, `agent_tier`, then the `api` / `mcp_server` interfaces, and import-linter enforces the boundaries. Hermes is the agent harness. alt-agi supplies the skills, the typed tools, the evidence ledger and the verification.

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
| [Engineer agent](docs/concepts/agent-engineer.md) | Human-gated fix and skill-graduation PRs from the Pi engineer. It never calls alt-agi |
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
| [How a person uses it](docs/concepts/personas.md#how-a-person-actually-uses-it) | The office, the pot, and the cadence of each approach |
| [One evening in Mattermost](docs/guides/mattermost-scenarios.md) | The swing-pot journey that was walked, from the menu through a 15% breach |
| [Backup and restore](docs/reference/backup-and-restore.md) | `EXPORT DATABASE` backups, offline restore |
| [Contributing](CONTRIBUTING.md) | Setup, tests, and the labels every issue uses |
| [Security](SECURITY.md) | How to report a vulnerability in private |
| [Engineering quality](docs/engineering/quality.md) | Standards, gates and scorecard |

## License

MIT, see [LICENSE](LICENSE).
