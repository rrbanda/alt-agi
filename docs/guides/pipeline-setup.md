---
title: Pipeline Setup
description: Configure the autonomous deterministic pipeline and optional LLM enhancement with any OpenAI-compatible provider.
---

# How to Set Up the Autonomous Pipeline

alt-agi includes a background pipeline that runs intelligence skills on a schedule. This guide explains how to enable it, configure the right mode for your situation, and add LLM enhancement.

**Start in shadow mode** — verify the deterministic pipeline produces reasonable output before enabling LLM enhancement.

> [!WARNING]
> Do not enable `PIPELINE_ENABLED=true` in `active_paper` mode until shadow mode has validated the deterministic pipeline output for at least one full week of sessions. Gate decisions in `active_paper` mode directly affect submitted quantities.

---

## The two tiers

| Tier | What runs | Speed | Requires |
|---|---|---|---|
| Deterministic | math-only analytics (realized vol, breadth, ranking) | ~25 seconds | nothing beyond alt-agi |
| LLM-enhanced | Hermes / OpenAI / Anthropic / Ollama enhancement | +30–120 seconds | LLM API key or local model |

The deterministic tier always runs first and is immediately useful without an LLM. The LLM tier runs asynchronously and supersedes the deterministic record when complete — the strategy sees the LLM-enhanced record for all subsequent reads.

---

## Step 1 — Start in shadow mode (default)

By default, `ALT_AGI_PIPELINE_ENABLED=false`. Shadow mode means:

- The pipeline does **not** run
- Intelligence is not generated automatically
- Gate decisions fail open (strategy runs at baseline)
- You can manually trigger skills via Hermes or the trigger endpoint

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
2. **catalyst-research** — fetches SEC filings and news for top candidates, classifies catalysts (keyword-based by default), publishes `CatalystAssessment`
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

**Tip:** Use manual trigger to test a new skill or config change without waiting for the next market session.

---

## Step 4 — Add LLM enhancement

The pipeline supports four LLM providers. All use the OpenAI chat/completions format, so the same `call_llm()` logic applies regardless of provider.

### Hermes (NousResearch — default for alt-agi)

```bash
ALT_AGI_LLM_PROVIDER=hermes
ALT_AGI_LLM_API_URL=http://hermes:8080      # Hermes container URL
ALT_AGI_LLM_API_KEY=your-maas-api-key
ALT_AGI_LLM_MODEL=hermes                   # resolved from PIPELINE_HERMES_URL fallback
```

### OpenAI

```bash
ALT_AGI_LLM_PROVIDER=openai
ALT_AGI_LLM_API_URL=https://api.openai.com/v1
ALT_AGI_LLM_API_KEY=sk-...
ALT_AGI_LLM_MODEL=gpt-4o
```

### Anthropic

```bash
ALT_AGI_LLM_PROVIDER=anthropic
ALT_AGI_LLM_API_URL=https://api.anthropic.com/v1
ALT_AGI_LLM_API_KEY=sk-ant-...
ALT_AGI_LLM_MODEL=claude-sonnet-4-5
```

### Ollama (local, no API key)

```bash
ALT_AGI_LLM_PROVIDER=ollama
ALT_AGI_LLM_API_URL=http://localhost:11434/v1
ALT_AGI_LLM_MODEL=llama3
# ALT_AGI_LLM_API_KEY not needed for Ollama
```

**What LLM enhancement does — step by step:**

After the deterministic pipeline completes, the enhancement runs three skills asynchronously. Each skill stage is independently exception-guarded:

1. **market-regime** — fetches `/v1/market-data/regime-inputs`, sends a structured system prompt with the full `MarketRegimeAssessment` JSON schema to the LLM. Parses the JSON response. Publishes a new intelligence record superseding the deterministic one.

2. **catalyst-research** — fetches `/v1/market-data/news` and `/v1/market-data/sec-filings` for the top candidates. Sends data + `CatalystAssessment` schema to the LLM. Parses and publishes.

3. **opportunity-ranking** — fetches the LLM-enhanced regime and catalyst records just published. Sends candidate list + intelligence context + `CandidateRanking` schema to the LLM. Parses and publishes.

Each published record has `model_id=<provider>-<model>` and `supersedes_id` pointing to the deterministic record. After this, `GET /v1/intelligence` returns the LLM-enhanced records (the deterministic ones are still in DuckDB under `/v1/intelligence/history`).

> [!NOTE]
> If the LLM is unreachable, returns invalid JSON, or times out, the exception is caught and logged at DEBUG level. The deterministic record remains the current intelligence. The pipeline never blocks on LLM availability — each skill stage fails independently.

---

## Step 5 — Nemotron for catalyst classification (optional)

The catalyst-research skill uses keyword matching by default. For higher-precision classification, enable Nemotron 3.5 Decision 8B:

```bash
ALT_AGI_PIPELINE_NEMOTRON_URL=http://nemotron:8080/v1
ALT_AGI_PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD=0.75
```

When set, Nemotron classifies catalyst type (EARNINGS_BEAT, ANALYST_UPGRADE, FDA_APPROVAL, etc.) with a confidence score. Classifications below the threshold fall back to keyword matching.

---

## Step 6 — Monitor pipeline runs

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
    "llm_provider": "openai",
    "llm_model": "gpt-4o",
    "nemotron_enabled": false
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

## Step 7 — Circuit breaker

If a pipeline run exceeds `ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS`, the pipeline cancels the in-progress skill and logs the failure. The partially-completed skills remain in the database — the run is not rolled back.

```bash
# Set a longer timeout for LLM-enhanced runs (the LLM can take 60-120 seconds)
ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS=180
```

**Warning:** Set `MAX_RUNTIME_SECONDS` to at least 2× your expected LLM response time. If the circuit breaker fires every run, check the LLM endpoint latency first.

---

## Recommended progression

```
Day 1–5:   PIPELINE_ENABLED=false — baseline, no intelligence
Day 6–10:  PIPELINE_ENABLED=true — deterministic only, verify outputs
Day 11+:   Add LLM_API_URL — LLM enhancement enabled
Week 3+:   Review /v1/intelligence/skill-coverage and /v1/session/history
           to verify skills are running and intelligence is being consumed
```

---

## Autonomous pipeline vs manual Hermes

| Mode | Timing | Use case |
|---|---|---|
| `PIPELINE_ENABLED=false` | On demand | Development, one-off analysis |
| `PIPELINE_ENABLED=true`, no LLM | ~30s after session start | Production deterministic only |
| `PIPELINE_ENABLED=true` + LLM | ~30s deterministic, +60s LLM | Production with enrichment |
| Hermes prompted manually | Whenever you trigger | Debugging, specific skill runs |

---

## Next steps

- [Skill Development](skill-development.md) — write custom skills that publish into the pipeline
- [Pipeline API](../reference/api/pipeline.md) — status, runs, and manual trigger endpoints
- [Monitoring](../deployment/monitoring.md) — track pipeline run frequency and latency in Grafana
