---
title: Pipeline Setup
description: Configure the autonomous deterministic pipeline and agent tier with any pluggable agent harness.
---

# How to Set Up the Autonomous Pipeline

alt-agi includes a background pipeline that produces intelligence on a schedule. This guide explains how to enable it, configure the right mode for your situation, and connect the agent tier.

**Start in shadow mode** — verify the deterministic pipeline produces reasonable output before enabling the agent tier.

> [!WARNING]
> Do not enable `PIPELINE_ENABLED=true` in `active_paper` mode until shadow mode has validated the deterministic pipeline output for at least one full week of sessions. Gate decisions in `active_paper` mode directly affect submitted quantities.

---

## The two tiers

| Tier | What runs | Speed | Requires |
|---|---|---|---|
| Deterministic | math-only analytics (realized vol, breadth, ranking) | ~25 seconds | nothing beyond alt-agi |
| Agent | agent harness runs skills via terminal tool, publishes superseding records | +60–300 seconds | ALT_AGI_AGENT_URL pointing to a running agent gateway |

The deterministic tier always runs first and is immediately useful. The agent tier runs asynchronously after the deterministic run completes — it invokes skills on the agent gateway. The agent auto-loads the matching SKILL.md, executes Python via its terminal tool, and publishes superseding intelligence records. Strategy queries automatically return the agent-enriched records once published.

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

## Step 4 — Add the agent tier

The agent tier sends skill slash-commands to any pluggable agent gateway. The agent auto-loads SKILL.md files, executes them using its terminal tool (Python + httpx), and publishes superseding intelligence records with richer analysis — full SEC text, narrative regime assessment, contextual ranking rationale.

```bash
ALT_AGI_AGENT_URL=http://agent:8642        # agent gateway endpoint
ALT_AGI_AGENT_API_KEY=your-agent-api-key   # bearer token for agent gateway
ALT_AGI_AGENT_MODEL=hermes-agent           # model name the gateway exposes
```

The reference implementation is Hermes (NousResearch). Any agent gateway that:
- Accepts `POST /v1/chat/completions` with OpenAI message format
- Loads skills from an `external_dirs` path when the message starts with `/skill-name`
- Executes Python via a terminal tool

is a compatible agent harness.

**What the agent tier does:**

After the deterministic run completes, the pipeline sends three skill tasks to the agent gateway:

1. `POST /v1/chat/completions` → `{"content": "/market-regime session=... strategy=..."}`
2. `POST /v1/chat/completions` → `{"content": "/catalyst-research session=... symbols=..."}`
3. `POST /v1/chat/completions` → `{"content": "/opportunity-ranking session=... snap=..."}`

The agent resolves `/market-regime` → `skills/market-regime/SKILL.md`, executes the procedure, and calls `/v1/intelligence` to publish a superseding record. The pipeline does not parse the agent's response — the records are already in DuckDB.

> [!NOTE]
> If the agent gateway is unreachable, times out, or returns an error, the exception is caught and logged at WARNING level. The deterministic record remains the current intelligence. Each skill is guarded independently — a failed market-regime does not prevent catalyst-research from running.

---

## Step 5 — Set up the agent harness (Hermes reference implementation)

The Hermes profile config lives at `agent-profiles/hermes/default/config.yaml`. Copy it to the Hermes profiles directory:

```bash
# On the machine running Hermes
mkdir -p ~/.hermes/profiles/default
cp agent-profiles/hermes/default/config.yaml ~/.hermes/profiles/default/config.yaml

# Create a .env in the profile directory for credentials
# LLM_BASE_URL: any OpenAI-compatible endpoint (e.g. https://api.openai.com/v1,
#               a local vLLM or Ollama server, or any other compatible gateway)
cat > ~/.hermes/profiles/default/.env << 'EOF'
LLM_API_KEY=<your-llm-api-key>
LLM_BASE_URL=<your-openai-compatible-base-url>
LLM_MODEL=<your-model-id>
ALT_AGI_API_URL=http://127.0.0.1:8090
ALT_AGI_API_TOKEN=<your-alt-agi-token>
ALT_AGI_STRATEGY_ID=ALT-ORB-01
EOF
```

Using Podman Compose, the agent profile and skills directory are auto-mounted:

```bash
# Start the agent service
podman compose -f compose.dev.yaml --profile agent up -d agent
```

The `agent` service (defined in `compose.dev.yaml`) mounts `./skills:/workspace/skills:ro` and the agent profile config. Set `ALT_AGI_AGENT_URL=http://127.0.0.1:8642` in the alt-agi service environment.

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

If a pipeline run exceeds `ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS`, the pipeline cancels the in-progress skill and logs the failure. The partially-completed skills remain in the database — the run is not rolled back. The agent tier runs asynchronously after the deterministic run, so its timeout is independent (300s per skill).

```bash
# Deterministic tier
ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS=90

# Agent tier timeout is per-skill (default 300s, set in adapters/agent_harness.py)
# If the agent times out on market-regime, catalyst-research still runs independently
```

---

## Recommended progression

```
Day 1–5:   PIPELINE_ENABLED=false — baseline, no intelligence
Day 6–10:  PIPELINE_ENABLED=true — deterministic only, verify outputs
Day 11+:   Add AGENT_URL — agent tier enabled, superseding records appear
Week 3+:   Review /v1/intelligence/skill-coverage and /v1/session/history
           to verify skills are running and intelligence is being consumed
```

---

## Autonomous pipeline vs manual agent invocation

| Mode | Timing | Use case |
|---|---|---|
| `PIPELINE_ENABLED=false` | On demand | Development, one-off analysis |
| `PIPELINE_ENABLED=true`, no AGENT_URL | ~30s after session start | Production deterministic only |
| `PIPELINE_ENABLED=true` + AGENT_URL | ~30s deterministic, +60–300s agent | Production with enrichment |
| Agent prompted manually | Whenever you trigger | Debugging, specific skill runs |

---

## Next steps

- [Skill Development](skill-development.md) — write custom skills that publish into the pipeline
- [Pipeline API](../reference/api/pipeline.md) — status, runs, and manual trigger endpoints
- [Monitoring](../deployment/monitoring.md) — track pipeline run frequency and latency in Grafana
