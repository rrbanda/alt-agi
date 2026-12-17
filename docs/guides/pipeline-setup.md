---
title: Pipeline Setup
description: Configure the autonomous deterministic pipeline and agent tier with any pluggable agent harness.
---

# How to Set Up the Autonomous Pipeline

alt-agi includes a background pipeline that produces intelligence on a schedule. This guide explains how to enable it, configure the right mode for your situation, and connect the agent tier.

**Start in shadow mode** — verify the deterministic pipeline produces reasonable output before enabling the agent tier (which is advisory and off the order path).

> [!WARNING]
> Do not enable `PIPELINE_ENABLED=true` in `active_paper` mode until shadow mode has validated the deterministic pipeline output for at least one full week of sessions. Gate decisions in `active_paper` mode directly affect submitted quantities.

---

## The two tiers

| Tier | What runs | Speed | Requires |
|---|---|---|---|
| Deterministic | math-only analytics (realized vol, breadth, ranking) | ~25 seconds | nothing beyond alt-agi |
| Agent (mandatory, off the order path) | post-close schedule (session-debrief, regime-review, catalyst-review, pipeline-audit, strategy-optimization) + on-demand analysis via typed MCP tools; advisory records only | 16:15–16:40 ET / on demand | ALT_AGI_AGENT_URL pointing to a running agent gateway |

The deterministic tier produces the decision of record. The agent tier never runs on the order path: it reviews the session after the close and answers on-demand research requests, publishing advisory analyses (`AdvisoryAnalysis`) and experiment proposals that never supersede deterministic records.

---

## Step 1 — Start in shadow mode (default)

By default, `ALT_AGI_PIPELINE_ENABLED=false`. Shadow mode means:

- The pipeline does **not** run
- Intelligence is not generated automatically
- Gate decisions fail open (strategy runs at baseline)
- You can manually invoke skills against a running agent harness

This is the right starting point. Run for a few sessions with `PIPELINE_ENABLED=false` to verify your strategy works without intelligence, then enable the pipeline.

---

## Step 2 — Enable the deterministic pipeline

```bash
# Minimum required env vars
ALT_AGI_PIPELINE_ENABLED=true
ALT_AGI_PIPELINE_POLL_INTERVAL_SECONDS=30   # check for work every 30 seconds
ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS=90     # circuit breaker — kill run after 90s
ALT_AGI_PIPELINE_INSTALLATION_ID=pipeline-runner-01
```

Add to your `.env` file or container environment and restart the service.

**What the deterministic pipeline does:**

The pipeline runs a 3-skill chain on each session date, in order:

1. **market-regime** — fetches SPY/QQQ/VIX from Yahoo Finance via `/v1/market-data/regime-inputs`, runs `/v1/analytics/market`, publishes `MarketRegimeAssessment`
2. **catalyst-research** — fetches SEC filings and news for top candidates, classifies catalysts (keyword-based by default, Nemotron Decision when configured), publishes `CatalystAssessment`
3. **opportunity-ranking** — scores and ranks candidates using regime + catalyst context, publishes `CandidateRanking`

Each skill writes an intelligence record immediately. If the circuit breaker fires (`MAX_RUNTIME_SECONDS` exceeded), the in-progress skill is abandoned and the pipeline logs the failure.

**Verify it's running:**

```bash
# Check pipeline status
curl -H "Authorization: Bearer $TOKEN" http://localhost:8090/v1/pipeline/status

# View recent runs
curl -H "Authorization: Bearer $TOKEN" http://localhost:8090/v1/pipeline/runs
```

---

## Step 3 — Trigger a run manually

Useful for testing without waiting for the poll interval:

```bash
# Trigger the full skill chain for today's session
curl -X POST -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"strategy_id": "ALT-ORB-01", "session_date": "2026-12-15"}' \
  http://localhost:8090/v1/pipeline/trigger
```

---

## Step 4 — Configure the agent tier (mandatory, off the order path)

```bash
ALT_AGI_AGENT_URL=http://hermes:8642         # Hermes API server on the bridge network
ALT_AGI_AGENT_API_KEY=<HERMES_API_SERVER_KEY> # same secret as Hermes API_SERVER_KEY
ALT_AGI_AGENT_SCHEDULE=session-debrief@16:15,regime-review@16:20,catalyst-review@16:25,pipeline-audit@16:30,strategy-optimization@16:40   # ET, trading days
ALT_AGI_AGENT_DAILY_TOKEN_BUDGET=0            # 0 = unlimited (default); usage still measured
# The agent's own write-scoped principal (never the admin/legacy token):
ALT_AGI_API_TOKENS='[..., {"name":"hermes","token_sha256":"<sha256 of ALT_AGI_HERMES_TOKEN>","scopes":["write"]}]'
```

**What the agent tier does**

- **Post-close schedule** — once per NYSE trading day each `AGENT_SCHEDULE` entry runs
  (one at a time, in time order): `session-debrief`, `regime-review`, `catalyst-review`.
  Skipped with a recorded reason when the daily token budget cannot fit another run.
- **Value measurement** — the agent's disagreements, hypotheses and open questions become
  findings that an operator reviews; `GET /v1/agent/value` reports whether the tier earns
  its cost ([Agent value measurement](../concepts/agent-value.md)).
- **On demand** — `POST /v1/agent/runs` (admin) with `{"skill": "<name>", "args": {...}}`
  for `performance-evaluation`, `execution-analysis`, `portfolio-analysis`,
  `quantitative-research`, `strategy-optimization`, `regime-review`, `catalyst-review`.
- Every run is recorded in `agent_runs` (`GET /v1/agent/runs`): status, usage, tools
  called, whether the skill was loaded, the records it produced and whether it was
  **verified** (completed, skill loaded, ≥ 1 record with its `producer_run_id`).

The agent reads and writes only through alt-agi's MCP tools at `/mcp`; write tools stamp
`producer_run_id` with the active run and publish advisory records only. If the gateway is
unreachable or a run fails, the result is recorded and nothing else is affected — the
deterministic records are never touched.

---

## Step 5 — Set up the agent harness (Hermes reference implementation)

`compose.yaml` runs Hermes with the API server enabled and the checked-in profile:

```bash
# .env: HERMES_API_SERVER_KEY, ALT_AGI_HERMES_TOKEN, LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
podman-compose up -d hermes                            # production compose (mandatory tier)
podman compose -f compose.dev.yaml --profile agent up -d agent   # dev stack
```

The profile `agent-profiles/hermes/altagi/config.yaml` is mounted at
`/opt/data/config.yaml` (`HERMES_HOME=/opt/data`). It connects Hermes to alt-agi's MCP
server (`mcp_servers.altagi`, streamable HTTP, `Authorization: Bearer
${ALT_AGI_HERMES_TOKEN}`), allows only the alt-agi tools, and disables the terminal,
code-execution, file, browser and web toolsets. Skills are mounted read-only at
`/workspace/skills`.

To run Hermes outside compose, copy the profile to `$HERMES_HOME/config.yaml`, export the
same variables plus `API_SERVER_ENABLED=true API_SERVER_KEY=... ALT_AGI_MCP_URL=http://<alt-agi>:8090/mcp`,
and start `hermes gateway run`.

---

## Step 6 — Nemotron for catalyst classification (optional)

The catalyst-research skill uses keyword matching by default. For higher-precision classification, enable Nemotron 3.5 Decision 8B:

```bash
ALT_AGI_PIPELINE_NEMOTRON_URL=http://nemotron:8080/v1
ALT_AGI_PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD=0.75
```

When set, Nemotron classifies catalyst type (EARNINGS_SURPRISE, ANALYST_ACTION, REGULATORY_EVENT, etc.) with a confidence score. Classifications below the threshold fall back to keyword matching.

---

## Step 7 — Monitor pipeline runs

```bash
# Latest pipeline status and config
curl -H "Authorization: Bearer $TOKEN" http://localhost:8090/v1/pipeline/status
```

Response:

```json
{
  "enabled": true,
  "running": false,
  "config": {
    "poll_interval_seconds": 30,
    "max_runtime_seconds": 90,
    "installation_id": "pipeline-runner-01",
    "agent_tier_enabled": true
  },
  "last_run": {
    "started_at": "2026-12-15T09:35:08Z",
    "completed_at": "2026-12-15T09:35:33Z",
    "status": "completed",
    "skills_run": 3,
    "duration_seconds": 25
  }
}
```

```bash
# Full run history (last 100 runs, in-memory — cleared on restart)
curl -H "Authorization: Bearer $TOKEN" http://localhost:8090/v1/pipeline/runs
```

---

## Step 8 — Circuit breaker

If a pipeline run exceeds `ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS`, the pipeline cancels the in-progress skill and logs the failure. The partially-completed skills remain in the database — the run is not rolled back. The agent tier is independent of the pipeline: each agent run has its own wall-clock budget (`ALT_AGI_AGENT_RUN_TIMEOUT_SECONDS`, default 900s) after which alt-agi stops it.

```bash
# Deterministic tier
ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS=90

# Agent tier: ALT_AGI_AGENT_RUN_TIMEOUT_SECONDS (default 900) per run, then POST /v1/runs/{id}/stop
```

---

## Recommended progression

```
Day 1–5:   PIPELINE_ENABLED=false — baseline, no intelligence
Day 6–10:  PIPELINE_ENABLED=true — deterministic only, verify outputs
Day 1+:    AGENT_URL is mandatory in production — post-close reviews and on-demand advisory analyses appear
Week 3+:   Review /v1/intelligence/skill-coverage and /v1/session/history
           to verify skills are running and intelligence is being consumed
```

---

## Autonomous pipeline vs manual agent invocation

| Mode | Timing | Use case |
|---|---|---|
| `PIPELINE_ENABLED=false` | On demand | Development, one-off analysis |
| `PIPELINE_ENABLED=true`, no AGENT_URL | ~30s after session start | Production deterministic only |
| `PIPELINE_ENABLED=true` + AGENT_URL | deterministic on schedule; agent 16:15–16:40 ET / on demand | Production with advisory debriefs |
| Agent prompted manually | Whenever you trigger | Debugging, specific skill runs |

---

## Next steps

- [Skill Development](skill-development.md) — write custom skills that publish into the pipeline
- [Pipeline API](../reference/api/pipeline.md) — status, runs, and manual trigger endpoints
- [Monitoring](../deployment/monitoring.md) — track pipeline run frequency and latency in Grafana
