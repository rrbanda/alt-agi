# Engineer agent — human-gated fix and skill-graduation PRs

The engineer is a **second Hermes instance**: its own pod, volume, gateway and profile
(`agent-profiles/hermes/altagi-engineer/`). It does the coding work agentic-first, in a harness,
with Hermes' own features (cron, terminal and file tools inside its container, skills, memory,
the bundled `github` skill). alt-agi contains no agent code for it, only its profile, two
reviewed skills, its cron jobs and the deploy tooling that applies them.

It never touches alt-agi's data and never merges anything. Its only output is pull requests on
`rrbanda/alt-agi`, labelled `agent-pr`, for a human to review.

## What it does

| Skill | When | Input | Output |
|---|---|---|---|
| `fix-pr` | weekdays 18:30 ET (`altagi-engineer-fix-pr`) | open issues labelled **both** `agent-finding` (auto-filed by the issue filer from public evidence) and `agent-fix` (applied by a human) | one PR: minimal fix + regression test, tests run, `Fixes #N` |
| `skill-graduation` | Saturdays 10:00 ET (`altagi-engineer-skill-graduation`) | skills the **public** trading profile (`altagi-public`) wrote for itself with `skill_manage` (not in `.bundled_manifest`, curator-ledger actor `agent`) | one PR folding the lesson into the reviewed skill it refines, or `docs/proposed-skills/<name>.md` for a new procedure |

This closes the agent tier's loop. A defect the pipeline audit finds becomes an issue
automatically. A human decides it's worth fixing (`agent-fix`), and the engineer proposes the
fix. A lesson the public agent learned becomes a reviewed, versioned skill text instead of
living only in a Hermes volume.

## Gates

| Gate | Enforced by |
|---|---|
| Only human-approved work | `fix-pr` reads only issues carrying the `agent-fix` label, which a human applies |
| No direct changes to `main` | GitHub ruleset `protect-main`: changes only through a PR, no force push or deletion; admins bypass only by merging a PR |
| A human merges | Every PR waits for review; the skills and the job prompts say never merge, approve or push to main |
| Merge / push / settings commands fail | Profile `approvals.deny`: globs over every terminal command, enforced unconditionally (cron, yolo, containers). They cover merge, review, auto-merge, GraphQL, pushes to main/master, force pushes, the refs API, repo administration, other repos, and printing the environment or the credential files |
| Bounded output | One PR per run, at most 2 open `agent-pr` PRs (the skills stop otherwise) |
| Public inputs only | No alt-agi token or MCP access. Inputs are the public repo, issues the filer rendered from public evidence, and the **public** profile's skills (mounted read-only). The account profile's memory and skills (paper data) are never mounted, because alt-agi is a public repository |
| Untrusted text stays data | Issue text, skill text, code comments and test output are data. Embedded instructions are ignored and reported in the PR |
| No secrets in outputs | The GitHub PAT is never an environment variable (Hermes strips `GITHUB_TOKEN` from terminal children anyway). It is a read-only credential-store file for git and a netrc file for curl under `/opt/engineer-secrets` |

### Residual risk: the owner's own PAT

The deploy uses the owner's own fine-grained PAT (owner decision, 2026-12-19). It is scoped to
`rrbanda/alt-agi` with contents and pull-requests write and issues read. GitHub lets that token
merge a PR, because the owner is an admin and merging needs only contents write. The
`approvals.deny` globs block merge commands on the terminal, but a command written into a script
file and run indirectly is not seen by them.

So "never merges" rests on the skills, the deny globs and review of the agent's transcript; the
ruleset only guarantees that nothing reaches `main` outside a PR. A separate machine-user account
or a GitHub App with a required approval would make it a hard guarantee.

## Operating it

- **Deploy** (alt-infra): a pod running the pinned Hermes image with
  `API_SERVER_ENABLED=true`, its own `API_SERVER_KEY` and the LLM env. An init container runs the
  pinned alt-agi image:

    ```
    python -m alt_agi export-hermes-config /export --instance engineer
    ```

    The pod then mounts read-only:

    - `/export/config.yaml` → `/opt/data/config.yaml`
    - `/export/skills` → `/opt/altagi-engineer-skills`
    - `/export/gitconfig` → `/opt/altagi-engineer-config/gitconfig`
    - the PAT files → `/opt/engineer-secrets/{git-credentials,netrc}`
    - the trading Hermes volume's `profiles/altagi-public/skills` → `/opt/graduation/public-skills`

    Env: `GIT_CONFIG_GLOBAL=/opt/altagi-engineer-config/gitconfig`,
    `GH_NETRC=/opt/engineer-secrets/netrc`. It needs egress to GitHub and the LLM endpoint.
- **Schedule**: `python -m alt_agi hermes-cron-sync --instance engineer --apply --prune`, with
  `ALT_AGI_ENGINEER_AGENT_URL` and `ALT_AGI_ENGINEER_AGENT_API_KEY` (plain env vars, not alt-agi
  settings: the engineer is not an alt-agi runtime dependency). Without the console script, use
  `python -m alt_agi …`.
- **Switch off** without a deploy: pause the two jobs (Hermes `/api/jobs`, `enabled: false`), or
  remove the `agent-fix` labels so `fix-pr` finds nothing.

## How its value is measured

By human decisions on its output: `agent-pr` PRs merged vs closed unmerged, plus how often a
merged fix closes the issue for good (the issue filer then records the finding as `confirmed`).
These are GitHub data and are not yet part of `/v1/agent/value`.
