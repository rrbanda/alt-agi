---
title: Hermes endpoint curls
description: Recorded curls of every alt-agi route that calls Hermes, taken while the market was closed.
---

# Hermes endpoint curls — 25 December 2026, 21:36 ET

The market was closed. Each call below was sent to `http://127.0.0.1:8090`. The read token is the container's cron-sync principal. The pipeline token is the pipeline principal (`write`, `paper`). Request tokens are not included. Response bodies are what the service returned.

`GET /v1/agent/status?refresh=true` reached Hermes: `GET {AGENT_URL}/v1/models` answered HTTP 200 in 28 ms. `GET /health` and `GET /v1/agent/status` returned the cached probe and did not call Hermes again.

The other routes in that pass were stopped before Hermes, because the pipeline token is not admin, copilot, monitoring, or the experiment runner. The pass under "With the matching principal" uses those principals. It started a session-debrief and a copilot question; both finished verified.

| Call | What it does when it is allowed | This run |
|---|---|---|
| `GET /health` | Reports the cached gateway probe. Does not call Hermes | 200, gateway up |
| `GET /v1/agent/status` | Same cache, plus the active run slots and today's schedule | 200, no active run, not a trading day |
| `GET /v1/agent/status?refresh=true` | Calls `GET {AGENT_URL}/v1/models` and replaces the cache | 200, Hermes HTTP 200, 28 ms |
| `POST /v1/agent/runs` | Admin. `POST {AGENT_URL}/v1/runs` for one skill | 403 `INSUFFICIENT_SCOPE` (admin) |
| `POST /v1/copilot/requests` | Copilot principal. Starts a copilot skill on `/v1/runs` | 403 `COPILOT_FORBIDDEN` for pipeline; 403 `INSUFFICIENT_SCOPE` for the read token |
| `POST /v1/lab/ideas` and `PUT /v1/lab/ideas/{id}` | Saves an idea, then `POST /p/<profile>/api/jobs/{id}/run` for research. Closed days skip the Hermes call | 422, required fields missing. Nothing saved |
| `POST /v1/lab/ideas/{id}/research` and `POST …/spec` | Records research or a spec, then runs the report job | 422, required fields missing. Nothing saved |
| `POST /v1/lab/specs/{id}/build`, `POST /v1/lab/trials/claim`, `POST /v1/lab/trials/{id}/results` | Runner only. A build or a finished trial runs the report job | 403 `EXPERIMENT_RUNNER_ONLY` |
| `POST /v1/ops/alerts/webhook` | Monitoring principal. A new domain alert is signed and posted to `{AGENT_WEBHOOK_URL}/webhooks/altagi-alert` | 403 `MONITORING_PRINCIPALS` |
| `POST /v1/ops/alerts/worker` | Worker-alert principal. Same forward when the alert qualifies | 403 `WORKER_ALERT_PRINCIPALS` |

## Health, cached gateway only

`GET /health` with no token. HTTP 200. Reports database readiness and the cached Hermes probe. This request did not call Hermes.

Response:

```json
{
  "status": "ok",
  "database": "ready",
  "schema_version": 26,
  "contract_version": "v1",
  "db_engine": "duckdb",
  "agent_tier": {
    "required": true,
    "configured": true,
    "gateway_up": true,
    "gateway_checked_at": "2026-12-26T02:37:03.362169+00:00"
  }
}
```

## Agent status, cached probe

`GET /v1/agent/status` with the read token. HTTP 200. Returns the cached probe, the run slots, and today's schedule. This request did not call Hermes.

Response:

```json
{
  "required": true,
  "configured": true,
  "mcp_enabled": true,
  "agent_principals": [
    "hermes",
    "hermes-chat",
    "hermes-public"
  ],
  "gateway": {
    "configured": true,
    "up": true,
    "status_code": 200,
    "latency_ms": 35,
    "error": null,
    "checked_at": "2026-12-26T02:37:03.362169+00:00"
  },
  "active_run": null,
  "chat_run": null,
  "office_run": null,
  "advisory_only": true,
  "schedule": {
    "session_date": "2026-12-25",
    "trading_day": false,
    "entries": [],
    "post_close_import": null
  },
  "budget": {
    "date": "2026-12-25",
    "daily_budget_tokens": null,
    "max_tokens_per_run": null,
    "used_tokens": 0,
    "remaining_tokens": null,
    "runs_today": 0,
    "can_start_run": true,
    "unlimited": true
  }
}
```

## Agent status, live Hermes probe

`GET /v1/agent/status?refresh=true` with the read token. HTTP 200. Calls `GET {AGENT_URL}/v1/models`. Hermes answered HTTP 200 in 28 ms. The checked-at time moved from `02:37:03Z` to `02:37:24Z`.

Response:

```json
{
  "required": true,
  "configured": true,
  "mcp_enabled": true,
  "agent_principals": [
    "hermes",
    "hermes-chat",
    "hermes-public"
  ],
  "gateway": {
    "configured": true,
    "up": true,
    "status_code": 200,
    "latency_ms": 28,
    "error": null,
    "checked_at": "2026-12-26T02:37:24.680848+00:00"
  },
  "active_run": null,
  "chat_run": null,
  "office_run": null,
  "advisory_only": true,
  "schedule": {
    "session_date": "2026-12-25",
    "trading_day": false,
    "entries": [],
    "post_close_import": null
  },
  "budget": {
    "date": "2026-12-25",
    "daily_budget_tokens": null,
    "max_tokens_per_run": null,
    "used_tokens": 0,
    "remaining_tokens": null,
    "runs_today": 0,
    "can_start_run": true,
    "unlimited": true
  }
}
```

## Start a skill now

`POST /v1/agent/runs` with the pipeline token. HTTP 403.

Request body:

```json
{
  "skill": "session-debrief",
  "args": {
    "session_date": "2026-12-24"
  }
}
```

Response:

```json
{
  "detail": {
    "error": "INSUFFICIENT_SCOPE",
    "required_scope": "admin",
    "principal": "pipeline"
  }
}
```

## Copilot question

`POST /v1/copilot/requests` with the pipeline token. HTTP 403.

Request body:

```json
{
  "text": "What did the last session do?",
  "mode": "ask"
}
```

Response:

```json
{
  "detail": {
    "error": "COPILOT_FORBIDDEN",
    "principal": "pipeline",
    "detail": "deterministic producers (the pipeline identity) may not start copilot runs"
  }
}
```

## Create a lab idea

`POST /v1/lab/ideas` with the pipeline token. HTTP 422.

Request body:

```json
{}
```

Response:

```json
{
  "detail": {
    "errors": [
      {
        "type": "missing",
        "loc": [
          "title"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "owner_words"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "universe"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "cadence"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "entries"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "exits"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "risk"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "goal"
        ],
        "msg": "Field required",
        "input": {}
      }
    ]
  }
}
```

## Refine a lab idea

`PUT /v1/lab/ideas/idea_64ab5bc7636e5930` with the pipeline token. HTTP 422.

Request body:

```json
{}
```

Response:

```json
{
  "detail": {
    "errors": [
      {
        "type": "missing",
        "loc": [
          "title"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "owner_words"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "universe"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "cadence"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "entries"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "exits"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "risk"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "goal"
        ],
        "msg": "Field required",
        "input": {}
      }
    ]
  }
}
```

## Publish lab research

`POST /v1/lab/ideas/idea_64ab5bc7636e5930/research` with the pipeline token. HTTP 422.

Request body:

```json
{}
```

Response:

```json
{
  "detail": {
    "errors": [
      {
        "type": "missing",
        "loc": [
          "knowledge_version"
        ],
        "msg": "Field required",
        "input": {
          "idea_id": "idea_64ab5bc7636e5930"
        }
      },
      {
        "type": "missing",
        "loc": [
          "cost"
        ],
        "msg": "Field required",
        "input": {
          "idea_id": "idea_64ab5bc7636e5930"
        }
      },
      {
        "type": "missing",
        "loc": [
          "data"
        ],
        "msg": "Field required",
        "input": {
          "idea_id": "idea_64ab5bc7636e5930"
        }
      },
      {
        "type": "missing",
        "loc": [
          "verdict"
        ],
        "msg": "Field required",
        "input": {
          "idea_id": "idea_64ab5bc7636e5930"
        }
      },
      {
        "type": "missing",
        "loc": [
          "reasons"
        ],
        "msg": "Field required",
        "input": {
          "idea_id": "idea_64ab5bc7636e5930"
        }
      }
    ]
  }
}
```

## Submit a lab spec

`POST /v1/lab/ideas/idea_64ab5bc7636e5930/spec` with the pipeline token. HTTP 422.

Request body:

```json
{}
```

Response:

```json
{
  "detail": {
    "errors": [
      {
        "type": "missing",
        "loc": [
          "schema"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "strategy_id"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "package"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "version"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "hypothesis"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "cadence"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "universe"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "rules"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "pass_rule"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "test_vectors"
        ],
        "msg": "Field required",
        "input": {}
      },
      {
        "type": "missing",
        "loc": [
          "source"
        ],
        "msg": "Field required",
        "input": {}
      }
    ]
  }
}
```

## Register a lab build

`POST /v1/lab/specs/spec_missing/build` with the pipeline token. HTTP 403.

Request body:

```json
{}
```

Response:

```json
{
  "detail": {
    "error": "EXPERIMENT_RUNNER_ONLY",
    "principal": "pipeline",
    "detail": "only experiment-runner principals ['experiment-runner'] may call this endpoint"
  }
}
```

## Claim a lab trial

`POST /v1/lab/trials/claim` with the pipeline token. HTTP 403.

Request body:

```json
{}
```

Response:

```json
{
  "detail": {
    "error": "EXPERIMENT_RUNNER_ONLY",
    "principal": "pipeline",
    "detail": "only experiment-runner principals ['experiment-runner'] may call this endpoint"
  }
}
```

## Post a lab trial result

`POST /v1/lab/trials/trial_missing/results` with the pipeline token. HTTP 403.

Request body:

```json
{}
```

Response:

```json
{
  "detail": {
    "error": "EXPERIMENT_RUNNER_ONLY",
    "principal": "pipeline",
    "detail": "only experiment-runner principals ['experiment-runner'] may call this endpoint"
  }
}
```

## Alertmanager webhook

`POST /v1/ops/alerts/webhook` with the pipeline token. HTTP 403. A complete Alertmanager v4 body was sent so the request passed validation. The monitoring-principal check refused it before any row was stored and before the Hermes webhook was signed. An earlier empty body had returned 422 for a missing `groupKey`; that call is not the one recorded here.

Request body:

```json
{
  "version": "4",
  "groupKey": "{}:{alertname=\"probe\"}",
  "status": "firing",
  "receiver": "alt-agi",
  "alerts": [
    {
      "status": "firing",
      "labels": {"alertname": "Probe", "severity": "info", "team": "infra"},
      "annotations": {"summary": "curl probe, not a real alert"},
      "startsAt": "2026-12-26T02:40:00Z",
      "fingerprint": "curl-probe-not-real"
    }
  ]
}
```

Response:

```json
{
  "detail": {
    "error": "PRINCIPAL_NOT_ALLOWED",
    "principal": "pipeline",
    "detail": "only principals listed in ALT_AGI_MONITORING_PRINCIPALS may call this endpoint"
  }
}
```

## Worker alert

`POST /v1/ops/alerts/worker` with the pipeline token. HTTP 403.

Request body:

```json
{
  "text": "probe",
  "event": "probe",
  "severity": "info"
}
```

Response:

```json
{
  "detail": {
    "error": "PRINCIPAL_NOT_ALLOWED",
    "principal": "pipeline",
    "detail": "only principals listed in ALT_AGI_WORKER_ALERT_PRINCIPALS may call this endpoint"
  }
}
```

## Start a skill, read token

`POST /v1/agent/runs` with the read token. HTTP 403.

Request body:

```json
{
  "skill": "session-debrief",
  "args": {}
}
```

Response:

```json
{
  "detail": {
    "error": "INSUFFICIENT_SCOPE",
    "required_scope": "admin",
    "principal": "cron-sync"
  }
}
```

## Copilot, read token

`POST /v1/copilot/requests` with the read token. HTTP 403.

Request body:

```json
{
  "text": "hello",
  "mode": "ask"
}
```

Response:

```json
{
  "detail": {
    "error": "INSUFFICIENT_SCOPE",
    "required_scope": "write",
    "principal": "cron-sync"
  }
}
```

## With the matching principal

A second pass mounted each principal's own podman secret into a short-lived container on the `intelligence-bridge` network and called alt-agi at `http://alt-agi:8090`. The secret values are not in this file.

Two of those calls reached Hermes `/v1/runs` and finished verified.

| Call | Principal | HTTP | Hermes |
|---|---|---|---|
| `POST /v1/agent/runs` session-debrief for 2026-12-24 | operator (admin) | 202 | Run `agr_b0cd38bd03f948ff9b5f52465c7f616d` completed, verified, outcome `published`. Record `agr_b0cd38bd03f948ff9b5f52465c7f616d-advisoryanalysis-3acc9848` |
| `POST /v1/copilot/requests` mode ask | operator, while that run was active | 409 `AGENT_BUSY` | Not called. The debrief still held the main slot |
| `POST /v1/copilot/requests` mode ask, retried after the debrief | operator (admin) | 202 | Run `agr_08a7ccdd000c47e4b19ac15911b10efe` (`operator-copilot`) completed, verified, outcome `published` |
| `POST /v1/copilot/requests` | alt-ui | 403 `INSUFFICIENT_SCOPE` | The deployed alt-ui token is `read`. Copilot needs write. Admin is the credential that can post it |
| `POST /v1/lab/trials/claim` | experiment-runner | 204 | Empty queue. The jobs API was not called |
| `POST /v1/lab/specs/spec_missing/build` | experiment-runner | 404 | Credential accepted. No such approved spec, so nothing was written |
| `POST /v1/lab/trials/trial_missing/results` | experiment-runner | 422 | Credential accepted. `lease_id` and `result` are required, so nothing was written |
| `POST /v1/ops/alerts/worker` severity info | orb-worker | 200 | Stored. Severity info does not qualify for the Hermes webhook. It auto-resolves at `2026-12-26T03:43:21Z` |
| `POST /v1/ops/alerts/webhook` severity info, team infra | monitoring | 200 | Stored, then resolved with a second call so it does not stay firing. Info plus team infra is not forwarded to Hermes |

Creating or refining a lab idea was not sent as a complete body. On a closed day the jobs bridge does not call Hermes even after a successful save, and a made-up idea would remain in the lab.

### Agent run

`POST /v1/agent/runs` as operator. HTTP 202.

```json
{"skill":"session-debrief","args":{"session_date":"2026-12-24"}}
```

```json
{"run_id":"agr_b0cd38bd03f948ff9b5f52465c7f616d","status":"queued","message":"Agent run started — poll GET /v1/agent/runs/{run_id}"}
```

Finished state:

```json
{"status":"completed","verified":true,"outcome":"published","error":null,"finished_at":"2026-12-26T02:44:45.168585+00:00","produced_record_ids":["agr_b0cd38bd03f948ff9b5f52465c7f616d-advisoryanalysis-3acc9848"]}
```

### Copilot

First attempt, operator, while the debrief was running. HTTP 409.

```json
{"detail":{"error":"AGENT_BUSY","detail":"agent run agr_b0cd38bd03f948ff9b5f52465c7f616d (session-debrief) is still active"}}
```

alt-ui, the named copilot principal. HTTP 403.

```json
{"detail":{"error":"INSUFFICIENT_SCOPE","required_scope":"write","principal":"alt-ui"}}
```

Retry as operator after the debrief. HTTP 202.

```json
{"request_id":"cop_206afc644374437898f0c6f8f2f71115","run_id":"agr_08a7ccdd000c47e4b19ac15911b10efe","status":"queued","mode":"ask","links":{"self":"/v1/copilot/requests/cop_206afc644374437898f0c6f8f2f71115","run":"/v1/agent/runs/agr_08a7ccdd000c47e4b19ac15911b10efe"}}
```

Finished state:

```json
{"skill":"operator-copilot","status":"completed","verified":true,"outcome":"published","finished_at":"2026-12-26T02:45:19.878703+00:00","produced_record_ids":["agr_08a7ccdd000c47e4b19ac15911b10efe-advisoryanalysis-245b899c"]}
```

### Experiment runner

`POST /v1/lab/trials/claim` HTTP 204, empty body.

`POST /v1/lab/specs/spec_missing/build` HTTP 404.

```json
{"detail":"no approved spec 'spec_missing'"}
```

`POST /v1/lab/trials/trial_missing/results` HTTP 422.

```json
{"detail":{"errors":[{"loc":["lease_id"],"msg":"Field required"},{"loc":["result"],"msg":"Field required"}]}}
```

### Alerts

`POST /v1/ops/alerts/worker` as orb-worker. HTTP 200.

```json
{"fingerprint":"worker:0effa25b23819f1c67c845878199e2fc8f29de9b55ef5fca858adc97b15cf2f8","status":"firing","deduplicated":false,"auto_resolves_at":"2026-12-26T03:43:21.540124+00:00"}
```

`POST /v1/ops/alerts/webhook` as monitoring, then the same fingerprint with `status: resolved`. Both HTTP 200.

```json
{"received":1,"stored":1,"heartbeats":0,"changed":1,"replays":0,"ignored_out_of_order":0}
```
