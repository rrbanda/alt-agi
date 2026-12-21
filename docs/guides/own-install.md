# Your own Altoguarda (single-owner install)

Each person can run the whole suite (alt-agi, its agent Hermes, alt-backend's paper trading, the
dashboard and Mattermost) on their own Mac, as its only owner, with their own accounts. Running
your own software on your own accounts avoids the multi-person questions
(`docs/product/ux-research.md`): there is one person per install. The deployment itself
(Podman pods, encrypted secrets, Mattermost, host jobs) is
`rrbanda/alt-infra`. This page is alt-agi's part.

## What alt-agi needs per install

| Setting | Value |
|---|---|
| `ALT_AGI_OWNER_PERSON_ID` | the owner's id, e.g. `sam` |
| `ALT_AGI_OWNER_DISPLAY_NAME` | e.g. `Sam` |
| `ALT_AGI_OWNER_PRINCIPALS` | default `alt-ui,hermes-chat`: their dashboard login and their Mattermost chat |
| `ALT_AGI_OWNER_STRATEGIES` | `ALT-ORB-01` when their alt-backend paper-trades it on their own Alpaca account; empty otherwise |
| `ALT_AGI_OWNER_MATTERMOST_USER_IDS` | their Mattermost user id |
| `ALT_AGI_API_TOKENS` | this install's own tokens (never another install's), including `alt-ui` and `hermes-chat` |
| `MATTERMOST_APPROVERS` (Hermes) | the owner's Mattermost user id: they approve their own diff cards |
| `ENGINEER_REPO` (engineer image) | their own fork of alt-agi, or leave the engineer off |

At every start alt-agi creates or updates the owner's person record from these settings
(`services/persons.ensure_owner`). Their logins then see their pots (`GET /v1/persons/me`, MCP
`get_my_pots`) with no admin step. In production an owner login that is an agent principal
(other than the chat principal), a role principal or a deterministic producer refuses to start.

Mattermost identities are **user ids, never usernames**: `ALT_AGI_OWNER_MATTERMOST_USER_IDS` is stored
as given, and Hermes matches `MATTERMOST_APPROVERS` literally. Resolve them at deploy time.

## A minimal install: no engineer, no issue filer, no experiment loop

A second owner's install leaves out the founder-only parts: the engineer image, the host issue filer
and the experiment-loop host job (runner and promoter). alt-agi checks role principals only for
overlaps, and a role token's scope only when the token exists, so the tokens of left-out roles are simply
not issued. Nothing else references them.

| Tokens (`ALT_AGI_API_TOKENS`) | Scope | Why |
|---|---|---|
| `pipeline` | write | the deterministic pipeline (also `ALT_AGI_PIPELINE_API_TOKEN`) |
| `hermes`, `hermes-public`, `hermes-chat` | write (`environments` paper / public / paper) | the agent's cron, public and chat profiles |
| `alt-ui` | write, `["paper"]` | the owner's dashboard login |
| `orb-worker` | write, `["paper"]` | alt-backend's worker (trade outcomes, worker alerts) |
| `monitoring` | write | Alertmanager webhook, `/metrics` |
| an admin principal (e.g. `operator`) | admin | the owner's operator actions |
| `altinfra-bridge` | read, `["paper"]` | optional: alt-infra's Mattermost bridge |

Not issued: `experiment-runner`, `experiment-promoter`, `issue-filer`. Then:

- `ALT_AGI_AGENT_AUTO_ESCALATE_SEVERITIES=` (empty) turns automatic escalation off. Otherwise defects
  wait for an issue filer and `AltAgiAgentEscalationsNotFiled` fires after 24 h.
- With no issue filer, agent findings close only through the owner's review
  (`POST /v1/agent/findings/{id}/review`, admin). Unreviewed findings fire
  `AltAgiAgentFindingsUnreviewed` after 7 days, and the value verdict, which counts issue closures, stays
  `COLLECTING` / `NO_VALUE_YET`. Drop those two rules on such installs, or review the findings.
- With no experiment runner there is no catalog. The agent's `strategy-optimization` run ends as a
  justified no-op and `create_experiment` stores proposals `NOT_RUNNABLE`.

## Autonomous paper trading on their own Alpaca account

alt-agi holds no broker credentials. The owner's Alpaca paper keys and expected account number are their
alt-backend's settings, from their install's secrets. alt-backend also needs, per install:
- a unique `INSTALLATION_ID` (empty, `test` or `fixture` makes its export report
  `is_production_deployment: false`, and alt-agi's backend import then refuses it);
- `ALTOGUARDA_PAPER_ACCOUNT_ID`;
- `ALT_AGI_API_URL` and token pointing at the owner's own alt-agi.

An Alpaca paper account under $25k equity hits the pattern-day-trader rules; the default $100k account
is fine. alt-backend trades ALT-ORB-01 and alt-agi
supplies the gate records, the measurement, the experiment loop and the evidence for paper → live,
exactly as on any install. Listing the strategy in `ALT_AGI_OWNER_STRATEGIES` shows it as their autonomous pot.

## Managing it with the agents

The owner runs their Altoguarda through Mattermost:

- **Hermes (`@analyst`):**
  - the reviews, onboarding and the check before a decision;
  - diff-card changes, which they approve themselves;
  - the strategy shelf and its readiness card.
- **HolmesGPT (`@sre`, alt-infra):** investigates and answers operational questions, read-only.
- **Deterministic executors** make every change, after the owner approves.
