# Personas — alt-agi for more than one strategy

alt-agi started as the intelligence service of one strategy: ALT-ORB-01, the opening-range
breakout the alt-backend worker trades. This page is the product and architecture of alt-agi
for **any** trader or investor, without changing what ALT-ORB-01 and alt-backend rely on.

## The product in one paragraph

For every person or strategy (a **profile**), alt-agi answers four questions around a
decision the person makes in their own brokerage: *what should I know* (public facts checked
against my rules), *what did I decide* (the decision record), *what happened* (the outcome
over my horizon) and *is this helping* (measured value). alt-agi never places, cancels or
sizes an order for an advisory profile. Only a **gate** profile (ALT-ORB-01 today) has its
records read by an execution system, and that system (alt-backend) owns the strategy code and
the execution.

## Split of responsibilities

| | alt-backend | alt-agi | Hermes (agent harness) |
|---|---|---|---|
| Strategy code, execution, brokerage | ✔ | — | — |
| Profile (who, rules), book copy, decisions, outcomes | exports what it executes | ✔ stores, validates | — |
| Public facts (prices, earnings, filings, halts, dividends, macro) | — | ✔ fetches (one provider layer) | reads via MCP |
| Deterministic checks (rules vs book vs facts) | — | ✔ | — |
| Agent work (reviews, briefs, chat) and when it runs | — | tools, record, verifier | ✔ |

## Domain model

- **Profile** (`persona_profiles`, one JSON document per `strategy_id`): identity (persona,
  category, horizon, decision right), a **template**, and a list of typed **rules**. A new
  persona is a profile record, not code. Builtin profiles — ALT-ORB-01 and one per template —
  are code; custom profiles live in the table. ALT-ORB-01's identity never depends on the table.
- **Rules** (discriminated by `kind`): `loss_limit`, `stand_down_names`, `flat_into_events`,
  `macro_blackout`, `max_weight`, `target_allocation`, `min_income`, `covered_calls_only`,
  `premium_budget`, `trend_filter`, `contribution_plan`. Ideas carry their own implicit rules
  (invalidation level, events inside the planned hold, new filings since the idea).
- **Templates** (code): the common personas — day trader, swing, event, short seller,
  options, premium seller, fundamental, income, allocator, tactical, retirement — each a
  default rule set and the skills that fit. A profile = template + its own values.
- **Person-owned records** (snapshots, account environments only): `EQUITY_BOOK` (cash,
  positions, fills, cash flows — never orders), `PROFILE_IDEA` (thesis, side, planned hold,
  invalidation, benchmark), `PROFILE_DECISION` (taken / declined), `PROFILE_OUTCOME`
  (decision + book + window; P&L computed on read).
- **Public facts** are never typed in by a person: alt-agi fetches them per symbol and day
  (close, trend, next earnings, trailing dividends, new SEC filings, halt status, macro prints)
  through the same providers as `/v1/market-data/*`, with per-fact source and data status.
- **ProfileCheck** (one typed output, deterministic producer): every rule evaluated against
  the book, the ideas and the facts → `ok | attention | breach | unknown` per rule, with the
  values and sources used. A fact a rule needs but could not be fetched is `unknown` and named,
  never silently clean. `clean` = every rule `ok`.

## Data in

1. **What alt-backend executes** (gate strategies today, any strategy it runs later): its
   provenance-verified export → snapshots, as ALT-ORB-01's import does.
2. **What a person does elsewhere**: the person tells the agent in Mattermost; the write is
   held for their approval in the thread (Hermes) and recorded as person-reported. Profiles
   and rules can also be set through `PUT /v1/profiles/{strategy_id}` by a UI.
3. **Public facts**: fetched by alt-agi. No broker credentials live in alt-agi.

## Agents

Two generic skills read the profile and its check through MCP and adapt to the persona:
`profile-review` (after the daily check: what broke, what changed, what to look at) and
`profile-copilot` (one question about one profile, through the Copilot API). Every claim is
grounded in the run's evidence ledger like any other agent record. A clean check is a
justified no-op. Hermes owns when reviews run (one cron job per active profile, silent when
there is nothing to review).

## ALT-ORB-01 guarantees

ALT-ORB-01 keeps its identity, skills, pipeline, levers and gate reports in code; the opening-
range chain ranks every CANDIDATES snapshot except builtin advisory profiles'; the API and
MCP changes are additive. `tests/integration/test_orb_independent_of_profiles.py` drops the
profile table and checks all of it.
