"""Agent harness adapter — invoke skills on any pluggable agent gateway.

The API contract this adapter targets is defined in contracts/agent-harness-api.yaml.
Any agent gateway implementing that contract can replace the reference implementation
(Hermes, NousResearch). The contract requires:

  POST {AGENT_URL}{RUNS_PATH}                 — async skill invocation (default, high performance)
  GET  {AGENT_URL}{RUNS_PATH}/{id}/events     — SSE event stream for run completion
  POST {AGENT_URL}{COMPLETIONS_PATH}          — sync skill invocation (fallback)

## Why async runs + SSE is the default

Skills (market-regime, catalyst-research, opportunity-ranking) run Python code that
makes multiple httpx calls to alt-agi — fetching SEC filings, news, analytics, and
publishing intelligence records. Total runtime is 60–300 seconds per skill. Blocking a
single HTTP connection for that duration is unreliable. The async runs path:
  - Returns a run_id immediately (non-blocking)
  - Streams real-time events: tool.started, message.delta, run.completed, run.failed
  - Has no HTTP connection timeout constraint on the client side
  - Gives observable progress (which tool the agent is running, when it publishes records)

Override with ALT_AGI_AGENT_INVOCATION_MODE=sync to fall back to /v1/chat/completions.

## Skill invocation convention (both modes)

User message content MUST begin with /{skill-name}:
  /market-regime session=2026-12-15 strategy=ALT-ORB-01
  /catalyst-research session=2026-12-15 strategy=ALT-ORB-01 symbols=AAPL,TSLA
  /opportunity-ranking session=2026-12-15 strategy=ALT-ORB-01 snap=snap-abc123

The gateway resolves /skill-name → skills/skill-name/SKILL.md from external_dirs,
runs Python via its terminal tool, and publishes records to alt-agi before returning.

## Hermes REST API — no published OpenAPI spec

Hermes has an OpenRPC spec for WebSocket/JSON-RPC (/api/ws) but NO formal OpenAPI spec
for the REST HTTP API. contracts/agent-harness-api.yaml is the authoritative contract
for what alt-agi requires from any pluggable agent harness.
"""
from __future__ import annotations

import json
import logging

import httpx

logger = logging.getLogger(__name__)

# Endpoint paths from contracts/agent-harness-api.yaml.
# Override via ALT_AGI_AGENT_COMPLETIONS_PATH / ALT_AGI_AGENT_RUNS_PATH in config.
COMPLETIONS_PATH = "/v1/chat/completions"
RUNS_PATH = "/v1/runs"


async def invoke_skill(
    agent_url: str,
    api_key: str,
    skill_name: str,
    args: str = "",
    model: str = "hermes-agent",
    timeout: float = 300.0,
    mode: str = "async",
    completions_path: str = COMPLETIONS_PATH,
    runs_path: str = RUNS_PATH,
) -> dict:
    """Invoke a skill on the agent gateway.

    Default mode is async (POST /v1/runs → stream SSE events). This avoids holding
    a long-lived HTTP connection for the duration of skill execution (60–300s) and
    gives real-time observability via tool activity events.

    Args:
        agent_url:         Agent gateway base URL (e.g. http://agent:8642)
        api_key:           Bearer token for the agent gateway
        skill_name:        Skill name matching a SKILL.md in the agent's external_dirs
        args:              Space-separated key=value args appended to the slash command
        model:             Model name the gateway exposes (ALT_AGI_AGENT_MODEL)
        timeout:           Total timeout for the skill to complete (seconds)
        mode:              "async" (POST /v1/runs + SSE) or "sync" (POST /v1/chat/completions)
        completions_path:  Path for sync mode (ALT_AGI_AGENT_COMPLETIONS_PATH)
        runs_path:         Path for async mode (ALT_AGI_AGENT_RUNS_PATH)

    Returns:
        Final event dict (async) or completions response dict (sync).
        Records are already published to alt-agi before this returns.
    """
    content = f"/{skill_name}"
    if args:
        content = f"{content} {args}"

    if mode == "async":
        return await _invoke_async(
            agent_url, api_key, content, model, timeout, runs_path
        )
    return await _invoke_sync(
        agent_url, api_key, content, model, timeout, completions_path
    )


async def _invoke_async(
    agent_url: str,
    api_key: str,
    content: str,
    model: str,
    timeout: float,
    runs_path: str,
) -> dict:
    """POST /v1/runs then stream GET /v1/runs/{id}/events until run.completed."""
    base = agent_url.rstrip("/")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    # 1. Submit the run
    submit_url = f"{base}{runs_path}"
    logger.debug("agent_harness: submitting run url=%s", submit_url)
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            submit_url,
            json={"input": content, "model": model},
            headers=headers,
        )
        resp.raise_for_status()
        run_id = resp.json()["run_id"]

    logger.debug("agent_harness: run_id=%s streaming events", run_id)

    # 2. Stream SSE events until run.completed or run.failed
    events_url = f"{base}{runs_path}/{run_id}/events"
    final_event: dict = {}

    async with httpx.AsyncClient(timeout=timeout) as client:
        async with client.stream(
            "GET", events_url, headers={k: v for k, v in headers.items() if k != "Content-Type"}
        ) as stream:
            async for raw_line in stream.aiter_lines():
                if not raw_line.startswith("data: "):
                    continue
                data = raw_line[6:].strip()
                if data == "[DONE]":
                    break
                try:
                    event = json.loads(data)
                except json.JSONDecodeError:
                    continue

                event_type = event.get("type", "")
                logger.debug("agent_harness: run_id=%s event=%s", run_id, event_type)

                if event_type == "run.completed":
                    final_event = event
                    break
                elif event_type == "run.failed":
                    error = event.get("error", "run failed")
                    raise RuntimeError(f"Agent run failed: {error}")

    return final_event


async def _invoke_sync(
    agent_url: str,
    api_key: str,
    content: str,
    model: str,
    timeout: float,
    completions_path: str,
) -> dict:
    """POST /v1/chat/completions — synchronous, blocks for skill duration."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    url = f"{agent_url.rstrip('/')}{completions_path}"
    logger.debug("agent_harness: invokeSkillSync url=%s", url)

    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            url,
            json={"model": model, "messages": [{"role": "user", "content": content}]},
            headers=headers,
        )
        resp.raise_for_status()
        return resp.json()


async def get_run_status(
    agent_url: str,
    api_key: str,
    run_id: str,
    runs_path: str = RUNS_PATH,
) -> dict:
    """GET /v1/runs/{run_id} — poll async run status.

    Returns dict with keys: run_id, status, output (when completed), error (when failed).
    Status values: started | running | completed | failed | cancelled
    """
    headers = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    url = f"{agent_url.rstrip('/')}{runs_path}/{run_id}"
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        return resp.json()
