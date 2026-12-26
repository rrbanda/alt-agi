# alt-agi

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Issues](https://img.shields.io/badge/issues-labels-1d76db.svg)](https://github.com/rrbanda/alt-agi/labels)

A person uses it in Mattermost. Hermes calls alt-agi. alt-agi never places an order. ALT-ORB-01 is the one strategy that trades, and [alt-backend](https://github.com/rrbanda/alt-backend) owns that worker. Every other approach is advisory: the person clicks in their own brokerage, and alt-agi holds them to rules they wrote.

[Labels](https://github.com/rrbanda/alt-agi/labels) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [One evening walked](docs/guides/mattermost-scenarios.md) · [Machine catalog](docs/reference/machine-catalog.md)

## Journeys

| They are trying to | Where | Who | They leave with |
|---|---|---|---|
| Know what is waiting | `#decisions` | `@chief` | The brief or the wrap. A quiet office is silence |
| Understand the strategy that trades for them | `#trading` | `@pm` | The session in plain English |
| See the public research | `#research` | `@analyst` | Posts only. `@analyst` does not chat |
| Run their own money | a DM with `@coach`, or `#pot-<label>` | `@coach` | Rules they wrote, a check before they click, a journal |
| Turn an idea into a test | `#lab` | `@quant` | A research note, then a spec they approve |

One `@coach` covers every advisory approach. The template sets the language and the cadence. ALT-ORB-01 is not one of those pots. Its day is `#trading`. The full map is [How a person uses it](docs/concepts/personas.md#how-a-person-actually-uses-it).

## Where the agent is useful

The worker reads only the deterministic gate, and it fails open. The agent explains, checks, proposes, and audits. It does not sit on the order path.

- **Explain.** `@pm` says what the session did. Every number has to appear in that run's evidence.
- **Check.** `@coach` runs the person's rules on the book as it would be after a trade they are considering.
- **Propose.** `@quant` offers one experiment. Deterministic code verdicts it. A person merges the pull request, or the strategy does not change.
- **Audit.** Public skills compare the morning records with public data and file a defect.
- **Prove.** Agent value stays `COLLECTING` until there is enough evidence.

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

The gate can only shrink or skip a trade. A verdict reaches the worker only after a person merges. `@coach`'s check ends at the person.

## Start

```bash
git clone https://github.com/rrbanda/alt-agi.git && cd alt-agi
uv sync
ALT_AGI_ENVIRONMENT=test ALT_AGI_DB_PATH=:memory: uv run alt-agi serve
```

Tests: `uv run pytest tests/unit tests/contract tests/integration tests/workflows tests/golden -q`

Production runs from [rrbanda/alt-infra](https://github.com/rrbanda/alt-infra). One process per DuckDB file. Code reference: [AGENTS.md](AGENTS.md). Endpoints: [machine catalog](docs/reference/machine-catalog.md).

## License

MIT, see [LICENSE](LICENSE).
