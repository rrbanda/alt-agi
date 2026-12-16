---
title: Error Codes
description: HTTP status codes, validation error envelope, and how to fix common errors returned by the API.
---

# Error Codes Reference

All API errors follow a consistent structure. Use the HTTP status code to route errors; use the `detail` body for diagnostics and retry logic.

---

## HTTP status codes

| Code | Meaning | When returned |
|---|---|---|
| `200` | OK | Successful GET; idempotent POST (record already existed with same content) |
| `201` | Created | Intelligence record or snapshot written for the first time |
| `401` | Unauthorized | Missing or invalid `Authorization: Bearer <token>` header |
| `404` | Not Found | Resource ID does not exist (intelligence_id, snapshot_id, experiment_id) |
| `409` | Conflict | Same ID submitted with different content (see ConflictError below) |
| `422` | Unprocessable Entity | Request body or query parameter failed validation |
| `429` | Too Many Requests | Rate limit exceeded (slowapi token bucket) |
| `503` | Service Unavailable | External dependency unavailable (backend not configured, Marketaux unreachable) |

---

## Error response envelope

All error responses include a `detail` field. For validation errors (422), `detail` contains a list of human-readable error strings:

```json
{
  "detail": {
    "errors": [
      "skill_name: field required",
      "valid_until must be after as_of",
      "typed_output does not conform to MarketRegimeAssessment schema: direction must be one of BULLISH, BEARISH, SIDEWAYS, MIXED"
    ]
  }
}
```

For auth errors (401):

```json
{"detail": "Not authenticated"}
```

For not-found errors (404):

```json
{"detail": "Intelligence record abc123 not found"}
```

---

## Common validation errors (422)

### Timestamp ordering

| Error message | Cause | Fix |
|---|---|---|
| `available_at cannot be before observed_at` | `available_at < observed_at` | Set `available_at` equal to or after `observed_at`. Represents when data became available to the system. |
| `valid_until must be after as_of` | `valid_until <= as_of` | Add at least 1 second: `valid_until = as_of + timedelta(hours=1)`. |
| `Timestamps must be timezone-aware` | Naive datetime without timezone | Add `Z` suffix or `+00:00` to all datetime strings. |

### Evidence chain

| Error message | Cause | Fix |
|---|---|---|
| `Duplicate evidence_id in evidence list` | Two `EvidenceEntry` items share the same `evidence_id` | Each evidence entry needs a unique `evidence_id`. Use `f"{source}-{observed_at}"`. |
| `Future evidence: observed_at > as_of` | Evidence claims to be from the future | The `evidence.observed_at` must be ≤ `as_of`. |
| `Unknown snapshot_id in input_snapshot_ids` | A snapshot ID referenced in `input_snapshot_ids` does not exist in the database | Write the snapshot first with `POST /v1/snapshots`. |

### Typed output validation

| Error message | Cause | Fix |
|---|---|---|
| `typed_output does not conform to <Type> schema` | Pydantic validation of `typed_output` dict failed against the declared `typed_output_type` | Check the [typed outputs reference](../concepts/typed-outputs.md) for required fields. |
| `typed_output_type must be one of [...]` | Unrecognized output type name | Use an exact name from the supported list (case-sensitive). |
| `INSUFFICIENT_DATA records cannot publish StrategyProfileRecommendation` | Trying to write a strategy recommendation when status is INSUFFICIENT_DATA | Either use a COMPLETE record or omit the `typed_output`. |
| `COMPLETE CandidateRanking requires candidate_snapshot_id` | A COMPLETE ranking is missing the required snapshot reference | Include `candidate_snapshot_id` in the `typed_output` dict. |

### Cross-scope validation

| Error message | Cause | Fix |
|---|---|---|
| `Snapshot strategy_id does not match intelligence strategy_id` | The snapshot was written for a different strategy | Use snapshots from the same `strategy_id` scope. |

### Import endpoint (POST /v1/import/backend)

| Error message | Cause | Fix |
|---|---|---|
| `PROVENANCE_REJECTED` | `is_production_deployment: false` in the backend capabilities response | The import endpoint only accepts data from production backend deployments. Use a production alt-backend instance. |

### Market data

| Error message | Cause | Fix |
|---|---|---|
| `CIK_NOT_FOUND` | SEC EDGAR has no CIK for this ticker | The company may not file with the SEC, or the ticker is incorrect. Skip or use a different symbol. |
| `Marketaux token not configured` | `MARKETAUX_API_TOKEN` is not set | Set the token in your environment, or don't call the news endpoint. |

---

## ConflictError (409)

alt-agi enforces strict idempotency at the record ID level:

| Scenario | Response |
|---|---|
| POST with same `intelligence_id` and identical content | `200 OK` with `{"status": "exists"}` |
| POST with same `intelligence_id` but different content | `409 Conflict` |
| POST with new `intelligence_id` | `201 Created` |

The system **never silently overwrites** an existing record. This protects the evidence chain — a published record is immutable.

**Recommended ID strategy:** Use a deterministic ID derived from the record's natural key so the same run always produces the same ID and benefits from idempotency:

```python
import hashlib

intelligence_id = hashlib.sha256(
    f"{skill_name}-{session_date}-{strategy_id}-{model_id}".encode()
).hexdigest()[:16]
```

If you need to update a record (e.g., LLM enhancement superseding a deterministic result), use `supersedes_id` on the new record rather than reusing the same ID.

---

## Rate limiting (429)

Endpoints apply a token-bucket rate limit per client IP. When exceeded:

```json
{"error": "Rate limit exceeded: 100 per minute"}
```

Backoff and retry after the `Retry-After` header value (seconds). Analytics and write endpoints have tighter limits than read endpoints.

---

## Authentication (401)

All endpoints except `GET /health` and `GET /health/trading-ready` require a Bearer token when `ENVIRONMENT != test`:

```
Authorization: Bearer <your-api-token>
```

A missing or invalid token returns:

```json
{"detail": "Not authenticated"}
```

In `development` environment, auth is required when `API_TOKEN` is non-empty. In `test`/`fixture` environment, auth is never required.

---

## Next steps

- [API Reference](index.md) — full endpoint listing with parameter tables and response shapes
- [Configuration](configuration.md) — set `ALT_AGI_API_TOKEN` and `ALT_AGI_ENVIRONMENT`
- [Strategy Integration](../guides/strategy-integration.md) — handle 409 ConflictError and 503 gracefully in your client
