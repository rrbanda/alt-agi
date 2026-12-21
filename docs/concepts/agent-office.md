# The agent office: roles, profiles and jobs by role

Spec 0002 (tasks R1–R4 of spec 0001). alt-agi's Hermes agents work as an office of roles. Each role
is one Hermes profile and one Mattermost bot, with its own persona, tools, principal and channel.

## The role registry

`agent-profiles/hermes/roles.yaml` lists the roles. `alt_agi/agent_tier/roles.py` loads and validates it.

| Role | Channel | Principal | Owns |
|---|---|---|---|
| `chief` | #decisions, DMs | `chief` (read-only) | the front door; no skills yet (spec 0007) |
| `pm` | #trading | `hermes` (chat: `hermes-chat`) | session-debrief, pipeline-audit, strategy-optimization, weekly-review, alert-investigation, the on-demand strategy skills and the strategy / operator copilots |
| `analyst` | #research | `hermes-public` | premarket-check, regime-review, catalyst-review |
| `coach` | one channel per pot, DMs | `hermes` (chat: `hermes-chat`) | profile-review, profile-feedback, profile-copilot, chat-action; one job per pot |
| `product` | #product | `hermes` | proposals; no skills yet (spec 0007) |

The loader enforces these rules:

- Every alt-agi skill (`AGENT_SKILLS`) and every cron job in `cron-jobs.yaml` belongs to exactly
  one role.
- Every tool is a real MCP tool.
- Pot changes and journal entries (`CHAT_ONLY_TOOLS`) exist only on a role's chat servers.
- A read-only role has no write tool, no chat write and no job.
- A role's workspace is a `${CHANNEL_<ROLE>}` placeholder, and no two roles share one.
- Each scheduled job has a deadline (HH:MM ET). Spec 0003 measures deliverables against it.

`pm` keeps `pipeline-audit`: the audit reads the paper-environment ranking, which the public-only
analyst token cannot see.

## One profile per role

`alt-agi export-hermes-config DEST` still writes the single-profile files (`DEST/config.yaml`,
`DEST/profiles/altagi-public/`, `DEST/skills/`) unchanged. It now also writes, for each role:

- `DEST/roles/<role>/config.yaml`: the default profile's hardening (model, disabled toolsets, memory,
  terminal backend, tool search off) with the role's own parts:
  - `mcp_servers` exposing only the role's tools, under the role's token;
  - explicit `platform_toolsets`. `api_server: []`, because only the default profile runs the API
    server and the webhook. `mattermost` follows the role's `chat` mode: `none` = `[]`, `read` =
    the read server, `actions` = the chat principal's servers, with writes behind Hermes' approval
    prompt;
  - the role's `mattermost:` settings, with placeholders.
- `DEST/roles/<role>/SOUL.md`: the persona. It covers who the agent is, where it posts, what it
  owns (skills, jobs, deadlines), its limits and hand-offs, and the rest of the office.

The deploy mounts each role directory at `/opt/data/profiles/<role>/`. It provides the tokens, the
`CHANNEL_*` ids and the bot credentials. `contracts/deploy-contract.json` → `hermes_roles` lists,
per role, the principal, the profile's env and its jobs. The analyst profile is delivery-only: its
memory must stay public, so nobody chats with it (`MATTERMOST_ALLOWED_USERS` stays unset).

## Jobs by role (`hermes-cron-sync --roles`)

Without `--roles`, the sync behaves exactly as before (single profile). With `--roles`:

- Every job in `cron-jobs.yaml` runs in its role's profile and delivers to
  `mattermost:<CHANNEL_<ROLE>>`. Event-only jobs (alert-investigation) stay in the default profile,
  which alone holds the webhook route, and still deliver to their role's channel.
- The sync resolves placeholders from its own environment. An unset or malformed one fails the sync
  before any write.
- @coach's single `altagi-pot-reviews` job is replaced by one `altagi-pot-<strategy_id>` job per
  advisory pot. The sync reads the pots from `GET /v1/profiles/reviews` with
  `ALT_AGI_CRON_SYNC_TOKEN`, and fails if it cannot read them: pots are never assumed empty. Each
  pot job:
  - delivers to the pot's own channel (`channel_id`, recorded by the deploy, spec 0004);
  - asks `get_pot_reviews` what is due for that pot (review, monthly feedback, heartbeat,
    re-confirmation) and replies `[SILENT]` when nothing is;
  - is staggered from 18:05 ET by `stagger_minutes`, because alt-agi keeps one active run.

  A pot without a recorded channel is reported as `skip` and keeps any job it already has. The pot's
  free-text label never enters a job prompt.
- `--prune` deletes the job of a deleted pot. It disables the single-profile copies the role
  profiles took over (in the default and `altagi-public` profiles).

To switch, the deploy runs `hermes-cron-sync --roles --apply --prune`, once the role profiles are
mounted and the channels exist. To roll back, it runs the plain sync again, which resumes the
disabled single-profile jobs, and unmounts the role profiles, which takes their jobs with them.
