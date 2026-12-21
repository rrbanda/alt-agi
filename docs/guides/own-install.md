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

## Autonomous paper trading on their own Alpaca account

alt-agi holds no broker credentials. The owner's Alpaca paper keys and expected account number
are their alt-backend's settings, from their install's secrets. alt-backend trades ALT-ORB-01 and alt-agi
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
