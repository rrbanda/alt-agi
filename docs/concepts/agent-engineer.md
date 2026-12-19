# Engineer agent — human-gated fix and skill-graduation PRs

The engineer is a **second Hermes instance**: its own pod, volume, gateway and profile
(`agent-profiles/hermes/altagi-engineer/`). It does the coding work agentic-first, in a harness,
with Hermes' own features (cron, terminal and file tools inside its container, skills, memory,
the bundled `github` skill). alt-agi contains no agent code for it, only its profile, two
reviewed skills, its cron jobs and the deploy tooling that applies them.

It never touches alt-agi's data and never merges anything. Its only output is pull requests on
`rrbanda/alt-agi`, labelled `agent-pr`, for a human to review.

## Engine: Pi (cutover in progress)

The engineer's engine is moving from a second Hermes instance to the **Pi coding-agent harness**
(`@mariozechner/pi-coding-agent`, pinned in `engineer/package.json` + `package-lock.json`). The
safety envelope does not change: the isolated network, no alt-agi token or MCP, the
`altoguarda-engineer` GitHub App (alt-agi only, cannot merge), `protect-main`, and the
`agent-fix` label gate. The Hermes engineer files stay until the Pi engineer has run cleanly for
a week after cutover.

- **Image `ghcr.io/rrbanda/alt-agi-engineer`** (`Containerfile.engineer`): Node LTS plus Pi
  (`npm ci --ignore-scripts`), python3 with the stdlib runner (`alt_agi/engineer/`), git, and uv.
  It runs as the unprivileged `node` user, with `/work` as HOME. Its contract is at
  `/app/contracts/deploy-contract.json` (`scripts/gen_engineer_contract.py`).
- **Who does what.** The deterministic runner owns every GitHub decision:
  - choosing the issue (both labels), the cap of 2 open agent PRs, the daily cap, and one PR
    per issue;
  - the clone and the `agent/...` branch;
  - forbidden-path checks and the runner's own tests;
  - commit, push (explicit refspec, `agent/*` only), and the PR with its `agent-pr` label.

  Its GitHub client is an allowlist: list issues and PRs, open a PR, add labels. Merge, review
  and everything else raise. **Pi only edits and tests code** in the clone. It runs headless
  (`pi -p --mode json --no-session --no-extensions --no-skills --no-prompt-templates
  --no-themes --tools read,bash,edit,write,grep,find,ls`) with a scrubbed environment and a git
  config **without** the credential helper, so Pi itself cannot push.
- **Model.** `models.json` is generated at start from `LLM_BASE_URL` / `LLM_MODEL` / `LLM_API`.
  `apiKey` is the env var name `LLM_API_KEY`, so no secret is written to disk. A larger model is a
  config change.
- **Prompts** (`engineer/prompts/`): `system.md` is appended to Pi's system prompt and holds the
  hard rules. `fix-pr.md` and `skill-graduation.md` are the reviewed Hermes skills converted, with
  the issue or candidate text wrapped as UNTRUSTED DATA. The cloned repository's `AGENTS.md`
  loads automatically.
- **Schedule** (`engineer/schedule.toml`, America/New_York): fix-pr runs weekdays at 18:30 and
  skill-graduation on Saturdays at 10:00. The in-image scheduler (`python -m alt_agi.engineer
  scheduler`) has no cron to sync. To pause, set `ENGINEER_PAUSED=1` or create the file
  `/work/PAUSED`.
- **Entrypoints:**
  - `scheduler` (default)
  - `run fix-pr|skill-graduation [--dry-run]`
  - `mint-once` / `mint-loop` (GitHub App tokens; the only containers that mount the App key)
  - `models-json`
  - `next-runs`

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
| No secrets in outputs | The GitHub token is never an environment variable (Hermes strips `GITHUB_TOKEN` from terminal children anyway). It is a 1-hour GitHub App installation token in a read-only credential-store file for git and a netrc file for curl under `/opt/engineer-secrets` |
| Network isolation | alt-infra runs the pod on its own network plus a persistent firewall in the podman VM: from the engineer subnet nothing on the VM or on private ranges is reachable (rootful netavark otherwise DNATs published host ports for every gateway); a post-deploy probe fails on any reachable stack port |

### GitHub identity: a GitHub App, so it cannot merge

The engineer authenticates as the GitHub App `altoguarda-engineer` (alt-infra
`bootstrap/github-apps`). It is installed on `rrbanda/alt-agi` only, with contents and
pull-requests write and issues read, and it is **not an admin**. The `protect-main` ruleset
needs a human approval to merge, and an App cannot approve its own PR, so the engineer
**cannot merge**. That is a GitHub guarantee, not a skill instruction. A token-minting sidecar
in the pod holds the App key and writes 1-hour installation tokens; the agent's container never
sees the key. (Until 2026-12-19 this section described the owner's own PAT and its residual
risk; the App replaced it.)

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
    - an emptyDir `/opt/engineer-secrets/{git-credentials,netrc}` holding 1-hour App tokens written
      by the pod's token-minting sidecar (the App key never reaches the agent container)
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
