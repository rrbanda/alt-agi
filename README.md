# alt-agi

**An investment team that explains a trading day, checks the rules you wrote, and leaves the order to you or to the desk.**

[![check](https://github.com/rrbanda/alt-agi/actions/workflows/build.yml/badge.svg)](https://github.com/rrbanda/alt-agi/actions/workflows/build.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

You talk to the investment team in a channel or a direct message. The team calls alt-agi. alt-agi never places an order. The desk trades one strategy, ALT-ORB-01, through [alt-backend](https://github.com/rrbanda/alt-backend), and only from a deterministic gate that can shrink or skip a trade. Every other approach is your mandate: you write the rules, you click in your own brokerage, and the team shows you what those rules say.

You touch the work in three places: ask, approve a card, decide.

[Labels](https://github.com/rrbanda/alt-agi/labels) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [One evening](docs/guides/mattermost-scenarios.md) · [Machine catalog](docs/reference/machine-catalog.md)

## What is distinct

Three jobs that usually get mixed. Here they stay apart.

| Job | What it does | What it will not do |
|---|---|---|
| Desk gate | The morning records can shrink or skip an ALT-ORB-01 entry. The worker reads only those deterministic records, and it fails open | Add a trade, increase a size, or read what the team wrote |
| Mandate | Your rules, your numbers, your book. The check shows what a trade you have not made would do to them | Invent a threshold, or say buy, sell, or how many shares |
| Experiment | One proposal inside the published catalog. Deterministic code scores the result that comes back | Trust the runner's own verdict, or change the strategy without a person merging the pull request |

A journal that does not know the rule, a chat that recommends a trade, and a backtest that grades itself each exist as their own tools. This system does not let them stand in for each other. It also does not yet claim the gate made money: that study stays `COLLECTING` until the evidence is enough.

## What it feels like

On the evening of 25 December 2026, a market holiday, the owner asked `@coach` for the approach menu and said not to create a pot yet. `@coach` returned the same menu everyone sees and stopped. The owner then stated a swing pot in their own words: purpose, horizon, a 15% concentration rule, and flat into earnings within one day.

The first approval card used rule names alt-agi does not store. The owner denied it. The next card used `max_weight` and `flat_into_events`. After approval, the pot existed: Fun money, cash later set to 2,000, no positions. A check of one share of AAPL, priced at $345.67, came back a breach at 17.28% of that book. The owner said they were not buying. Nothing was journaled.

That is one evening on one install. It is not a promise about every future question. The record of what was stored is [the evening that was walked](docs/guides/mattermost-scenarios.md).

## Why alt-agi

**1. The agent cannot send an order.** ALT-ORB-01's worker reads only the deterministic gate, and it fails open. Advisory pots end at the person. A profile that says buy, sell, or how many shares is refused.

**2. An investment team you can watch.** The chief, the portfolio manager, research, the mandate, and the quant each have a name, a channel, and skills. They answer in the thread where you spoke. Research posts and does not chat.

**3. A number has to come from a record, and a test locks it.** An agent answer is checked against the evidence of that run. The 17.28% above is the service dividing the price by the cash, not the model guessing. The same kind of case sits beside that function: a book, a price, and the answer that book must return. A change that breaks it fails the test run before it can ship. Those tests do not replay a market history, and they do not grade the model.

**4. A proposal is not a change.** `@quant` may offer one experiment inside the published catalog. Deterministic code verdicts it. The strategy changes only when a person merges the pull request.

**5. You own the rules.** Thresholds are numbers you typed. The book is what you report. The team drafts the card. You approve it.

## The investment team

| Seat | Where | What they do |
|---|---|---|
| Chief `@chief` | `#decisions` | Morning brief and evening wrap. Only what is waiting. Never a rule or a trade |
| Portfolio manager `@pm` | `#trading` | The desk. The ALT-ORB-01 session in plain English, after the close and when you ask |
| Research `@analyst` | `#research` | Public checks: premarket, regime, catalysts. Posts only |
| Mandate `@coach` | a direct message, or `#pot-<label>` | Your own book. Rules, the check before you click, the journal |
| Quant `@quant` | `#lab` | An idea, a research note, a spec you approve, then a verdict |

One `@coach` covers the menu: day trader, swing trader, allocator, and the rest. The template sets the language and when a review is due. A clean check is silence.

## Labels

Labels sort the work. They show on [Issues](https://github.com/rrbanda/alt-agi/issues) and on [the label list](https://github.com/rrbanda/alt-agi/labels). An issue takes one type and one area.

| Kind | Labels |
|---|---|
| Type | `bug` `enhancement` `documentation` `question` `good first issue` `help wanted` |
| Area | `area: gate` `area: pots` `area: office` `area: experiments` `area: ops` |
| Status | `status: needs-triage` `status: needs-spec` `status: blocked` |
| Severity | `severity:blocker` `severity:high` `severity:medium` `severity:low` |

`agent-finding`, `agent-fix`, and `agent-pr` are applied by the issue filer and the engineer. A feature stays `status: needs-spec` until a spec is approved. How to choose a label is in [CONTRIBUTING.md](CONTRIBUTING.md).

## Where the agent is useful

| The agent | The code underneath |
|---|---|
| Explains the session `@pm` already has on record | The gate and the fills, written without a model |
| Runs your rules on a trade you have not made | The weight, the earnings window, the drawdown, computed in the service |
| Offers one experiment | The catalog bounds and the verdict |
| Files a public defect | The morning records compared with public data |
| Stays quiet when the value is not shown | Agent value remains `COLLECTING` until the evidence is enough |

```mermaid
flowchart TB
  subgraph people [Person]
    person[Asks, approves a card, or journals what they did]
  end

  subgraph team [Investment team, advisory]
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

Each system has one job.

| System | Responsible for |
|---|---|
| **Chat** | The conversation. A message does not approve a card. You approve it in the thread |
| **Investment team** | When each seat speaks, the skills it follows, and the approval card |
| **alt-agi** | The records, the 56 tools, the evidence check, and the gate |
| **alt-backend** | ALT-ORB-01 orders, from the gate only |
| **Your brokerage** | Every advisory order |

## Start

```bash
git clone https://github.com/rrbanda/alt-agi.git && cd alt-agi
uv sync
ALT_AGI_ENVIRONMENT=test ALT_AGI_DB_PATH=:memory: uv run alt-agi serve
```

Tests: `uv run pytest tests/unit tests/contract tests/integration tests/workflows tests/golden -q`

Production is deployed from [rrbanda/alt-infra](https://github.com/rrbanda/alt-infra). The code reference is [AGENTS.md](AGENTS.md). The routes a machine calls are the [machine catalog](docs/reference/machine-catalog.md).

## License

MIT, see [LICENSE](LICENSE).
