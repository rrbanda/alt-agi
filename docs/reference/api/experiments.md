---
title: Experiments API
description: Create and record results for A/B strategy experiments with falsifiable hypotheses.
---

# Experiments

The experiments API manages improvement hypotheses with predeclared acceptance criteria. The agent tier `strategy-optimization` skill publishes `ExperimentSpecification` records; results are recorded after evaluation against historical data.

---

## `POST /v1/experiments`

Create an experiment specification with a falsifiable hypothesis and acceptance criteria.

**Auth required:** Yes

**Request body key fields:**

| Field | Required | Description |
|---|---|---|
| `experiment_id` | Yes | Unique experiment ID. |
| `strategy_id` | Yes | Strategy this experiment applies to. |
| `hypothesis` | Yes | The falsifiable claim (e.g. "Raising the RVOL threshold to 3.0 improves win rate by ≥5pp"). |
| `variant_description` | Yes | What changes in the variant. |
| `acceptance_criteria` | Yes | Dict of metric → threshold that must be met for the hypothesis to be accepted. |
| `evaluation_period_start` | Yes | ISO 8601 date — start of evaluation window. |
| `evaluation_period_end` | Yes | ISO 8601 date — end of evaluation window. |

---

## `GET /v1/experiments`

List all experiments for a strategy.

**Auth required:** Yes

**Query parameters:** `strategy_id`, `status` (`pending`, `accepted`, `rejected`), `limit` (default `20`).

---

## `GET /v1/experiments/{experiment_id}`

Retrieve a single experiment specification and its results.

**Auth required:** Yes

---

## `POST /v1/experiments/{experiment_id}/results`

Record a result for an experiment — baseline vs variant metrics with documented limitations.

**Auth required:** Yes

**Request body key fields:**

| Field | Required | Description |
|---|---|---|
| `result_id` | Yes | Unique result ID. |
| `baseline_metrics` | Yes | Dict of metric → value for the control. |
| `variant_metrics` | Yes | Dict of metric → value for the variant. |
| `verdict` | Yes | `ACCEPTED`, `REJECTED`, or `INCONCLUSIVE`. |
| `limitations` | Yes | List of strings — `BAR_MODELED` data assumptions, survivorship bias caveats, etc. |
| `evidence_ids` | No | Evidence entries linking to the data used. |

**Example:**

```bash
curl -X POST http://localhost:8090/v1/experiments/exp-rvol-threshold-01/results \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "result_id": "result-exp-rvol-01",
    "baseline_metrics": {"win_rate": "0.52", "expectancy": "87.50"},
    "variant_metrics": {"win_rate": "0.58", "expectancy": "112.00"},
    "verdict": "ACCEPTED",
    "limitations": [
      "BAR_MODELED data — fill prices assume mid-market execution",
      "20-session sample — insufficient for high-confidence conclusions"
    ]
  }'
```

---

## Next steps

- [Typed Outputs — ExperimentSpecification](../../concepts/typed-outputs.md) — the full schema
- [Skill Development Guide](../../guides/skill-development.md) — the `strategy-optimization` and `quantitative-research` skills produce these records
