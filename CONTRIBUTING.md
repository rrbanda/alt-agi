# Contributing to alt-agi

The product a person uses is described in the [README](README.md): the Mattermost journeys, where the agent helps, and the machine catalog underneath. Read that before changing behaviour. [AGENTS.md](AGENTS.md) is the reference for the code. A feature needs an approved spec ([specs/README.md](specs/README.md)). A fix needs an issue and a regression test.

## Labels

Every issue and pull request gets one **type** and one **area**. Add a **status** when it is not ready to build, and a **severity** on a defect.

| Label | Use it for |
|---|---|
| `bug` | Something that does not do what the records or the docs say |
| `enhancement` | A change to behaviour. It needs a spec before code |
| `documentation` | Docs, guides, or the README only |
| `question` | A request for explanation, not a change |
| `good first issue` | A small, well-bounded fix a newcomer can take |
| `help wanted` | Maintainer would like someone else to pick it up |
| `area: gate` | The deterministic pipeline and what the ALT-ORB-01 worker reads |
| `area: pots` | A person's pot, rules, book, journal, and the check before a click |
| `area: office` | Hermes, Mattermost, skills, and the copilots |
| `area: experiments` | Catalog, verdicts, proof cards, promotion |
| `area: ops` | Freshness, alerts, backups, metrics |
| `status: needs-triage` | Not yet sorted into a type and an area |
| `status: needs-spec` | A feature waiting for an approved spec |
| `status: blocked` | Waiting on a decision or another change |
| `severity:blocker` | The worker or a person's check is wrong in a way they cannot see |
| `severity:high` | Wrong result on a path someone uses |
| `severity:medium` | Wrong, with a workaround |
| `severity:low` | Cosmetic or rare |

`agent-finding`, `agent-fix`, `agent-pr`, and `severity:high` are also applied by the issue filer. Do not remove them from an escalated finding.

Security reports do not get a public issue. See [SECURITY.md](SECURITY.md).

## Development environment setup

```bash
git clone https://github.com/rrbanda/alt-agi.git
cd alt-agi
uv sync                    # install all dependencies including dev extras
```

No external services needed. Tests use in-memory DuckDB.

---

## Running tests

```bash
uv run pytest tests/unit tests/contract tests/integration tests/workflows tests/golden -q
uv run python scripts/quality_gate.py   # ratchets + hard caps for new code
uv run python scripts/gen_docs.py       # after changing endpoints / settings / tools / skills / alerts
```

Quality gates, hard caps for new code (no file > 600 SLOC, no function > 80 lines or
CC ≥ 15, no `global`, no import-linter exceptions) and the current scorecard:
[docs/engineering/quality.md](docs/engineering/quality.md).

`tests/agent/` needs a live Hermes gateway and is not part of the default run.
The main categories:

| Directory | What is tested |
|---|---|
| `tests/contract/` | Pydantic validation, API contract enforcement, JSON schema drift |
| `tests/unit/` | Analytics math (ATR, RSI, MACD, Sortino, VaR, GARCH, FTD, event bus) |
| `tests/integration/` | Full API lifecycle with in-memory DuckDB via ASGITransport |
| `tests/workflows/` | End-to-end workflows: pre-session, post-session, backend consumption, intelligence lifecycle |

Run a specific category:

```bash
uv run pytest tests/unit/ -v
uv run pytest tests/integration/ -v -k "test_session"
```

---

## Running the smoke test

```bash
# Start a local test server in the background
ALT_AGI_ENVIRONMENT=test ALT_AGI_DB_PATH=:memory: uv run alt-agi serve &
SERVER_PID=$!
sleep 2

# Run the smoke test
# smoke test against a running deployment: rrbanda/alt-infra scripts/smoke_test.sh

# Stop the server
kill $SERVER_PID
```

The smoke test exercises the core read/write paths (about 50 of the API's 91 operations — the experiment-loop, agent-tier and ops-alert endpoints are not covered), including market-data endpoints that degrade gracefully if Yahoo Finance / SEC EDGAR are unavailable.

---

## Code style

- Python 3.11+. All public functions must have type hints.
- Linting: `uv run ruff check alt_agi/`
- Formatting: `uv run ruff format alt_agi/`
- Decimal arithmetic for all financial quantities — never float.
- No comments that describe what the code does. Only comments that explain a non-obvious constraint or workaround.

---

## Adding a new typed output

Typed outputs are Pydantic v2 models published to `/v1/intelligence`. Follow these steps:

### 1. Define the model in `contracts/core.py`

```python
class MySignal(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    entry_price: Decimal
    stop_loss: Decimal
    target: Decimal
    methodology_id: str
    evidence_ids: list[str] = Field(default_factory=list)
```

Use `Decimal` for price/quantity fields. Use `str` enum fields for classification outputs. All datetime fields must be timezone-aware.

### 2. Register it in `contracts/export_schemas.py`

Add to `_MODELS`:

```python
"my_signal": MySignal,
```

Then re-export:

```bash
uv run python -m alt_agi.contracts.export_schemas
# Verifies no drift in existing schemas and writes contracts/v1/my_signal.json
```

### 3. Register the validator in `api/intelligence.py`

Add to `_VALID_TYPED_OUTPUT_TYPES` (the string set) and to `_build_validators()`:

```python
# In _VALID_TYPED_OUTPUT_TYPES:
"MySignal",

# In _build_validators():
from alt_agi.contracts.core import MySignal
_TYPED_OUTPUT_VALIDATORS["MySignal"] = MySignal
```

### 4. Write a contract test

Add a test in `tests/contract/` that validates a correctly-shaped dict passes and an incorrectly-shaped dict returns HTTP 422. See existing tests for the pattern.

---

## Adding a new Hermes skill

Skills are SKILL.md files discovered by the Hermes agent at runtime from `skills/external_dirs`. They are **not** stored in DuckDB.

### Directory structure

```
skills/
└── my-skill/
    └── SKILL.md
```

### SKILL.md format

```yaml
---
name: my-skill
description: "One line ≤60 chars — Hermes uses this for skill selection"
version: "1.0.0"
typed_output_type: MySignal
required_environment_variables:
  - name: ALT_AGI_API_URL
    prompt: "alt-agi service URL"
    default: "http://127.0.0.1:8090"
    required_for: all
  - name: ALT_AGI_API_TOKEN
    prompt: "Bearer token for alt-agi API"
    required_for: all
  - name: ALT_AGI_STRATEGY_ID
    prompt: "Strategy identifier"
    default: "ALT-ORB-01"
    required_for: all
---

## When to Use

(Describe when Hermes should load this skill — trigger conditions, session timing, what market state warrants it.)

## Steps

1. Read existing intelligence: `GET /v1/intelligence?typed_output_type=MySignal`
2. Fetch supporting data: `GET /v1/market-data/...`
3. Run analytics: `POST /v1/analytics/...`
4. Publish: `POST /v1/intelligence` with `typed_output_type: "MySignal"`

## Standard skill pattern

(Include the httpx code block from AGENTS.md "Standard skill pattern" section — Hermes executes it via execute_code.)
```

The `description` field must be ≤60 characters — Hermes enforces this for its system prompt token budget. Move all detail into the body sections.

### Register in `GET /v1/skills`

The skills endpoint reads from the filesystem. As long as the skill directory and SKILL.md exist under `skills/`, the endpoint will return it automatically.

---

## Schema drift check

The `contracts/v1/index.json` stores SHA-256 hashes of all exported schemas. The contract test suite runs `verify_drift()` on every test run. If you change a model without re-exporting, the drift test fails.

After changing any model in `contracts/core.py`:

```bash
uv run python -m alt_agi.contracts.export_schemas
uv run pytest tests/contract/ -v -k "drift"
```

---

## PR checklist

Before opening a pull request:

- [ ] `uv run pytest tests/ -v` — all tests pass
- [ ] `uv run python -m alt_agi.contracts.export_schemas` — no drift detected (or drift is intentional and index.json is committed)
- [ ] Smoke test passes against a local in-memory server
- [ ] New typed outputs have a corresponding contract test
- [ ] No float arithmetic for financial quantities (use Decimal)
- [ ] No comments describing what code does (only non-obvious constraints)
- [ ] Type hints on all new public functions

---

## Project layout quick reference

```
alt_agi/
├── api/           REST endpoints — one file per tag group
├── analytics/     Pure math functions — no I/O, no LLM
├── adapters/      External data sources (Yahoo Finance, SEC EDGAR, etc.)
├── contracts/     Pydantic v2 models + JSON schema export
├── storage/       DuckDB database + repository layer
├── pipeline/      Deterministic skill runner + Hermes trigger
├── config.py      All settings with ALT_AGI_ prefix
├── main.py        FastAPI lifespan, middleware, router registration
└── events.py      Async SSE event bus

skills/            Hermes SKILL.md files (filesystem, not DB)
contracts/v1/      Exported JSON Schemas + index.json (committed)
tests/             contract/ + unit/ + integration/
docs/              quickstart.md and other guides
```
