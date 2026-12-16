---
title: Skill Development
description: Write custom agent skills that publish typed intelligence records via the REST API.
---

# How to Write a Custom Skill

Skills are the intelligence producers in alt-agi. Each skill is a directory containing a `SKILL.md` file (the agent harness loads it as a tool) and Python code that calls the REST API to fetch data, run analytics, and publish a typed intelligence record.

This guide walks through creating a new skill from scratch, publishing a custom typed output, and testing it standalone.

> [!CAUTION]
> The `description` field in `SKILL.md` must be **≤60 characters**. It is matched by the agent harness for skill selection. Longer descriptions cause silent truncation and skill selection failures — the agent may never load your skill.

---

## What a skill is

```
skills/
└── my-skill/
    ├── SKILL.md          ← skill metadata + procedure (loaded by the agent harness)
    └── my_skill.py       ← Python code the agent executes via its terminal tool
```

The agent harness discovers skills via `skills.external_dirs` in its profile config. The `description` field in `SKILL.md` is matched by the agent harness for skill selection — it's the signal used to decide which skill to load for a given task.

**No imports from alt-agi internals.** Skills call the REST API only. This decoupling means skills work against any running alt-agi instance, including remote deployments.

---

## Step 1 — Create the directory structure

```bash
mkdir -p skills/my-skill
```

---

## Step 2 — Write SKILL.md

The frontmatter is parsed by the agent harness. Every field matters.

```markdown
---
name: my-skill
description: "One sentence, 60 chars max — this is what the agent reads"
version: 1.0.0
author: Your Name
license: MIT
platforms: [linux, macos, windows]
metadata:
  agent:
    tags: [trading, analysis]
    category: finance
    related_skills: [market-regime, opportunity-ranking]
required_environment_variables:
  - name: ALT_AGI_API_URL
    prompt: "alt-agi service URL"
    default: "http://127.0.0.1:8090"
    required_for: all
  - name: ALT_AGI_API_TOKEN
    prompt: "Bearer token for alt-agi API"
    required_for: all
  - name: ALT_AGI_STRATEGY_ID
    prompt: "Strategy identifier"
    default: "ALT-ORB-01"
    required_for: all
---

# My Skill

Brief description of what this skill assesses and when to use it.

## When to Use

Load when: ...
Skip when: ...

## Procedure

### Step 1 — Check for existing assessment
...

### Step 2 — Fetch data
...

### Step 3 — Publish intelligence
...
```

**Critical — description must be ≤60 characters.** It is matched verbatim by the agent harness for skill selection. A long description wastes token budget and can prevent other skills from loading. Count the characters:

```python
len("Assess volatility regime from VIX and realized vol")  # 50 — good
len("Comprehensive volatility regime assessment from VIX, realized vol, and options chain data")  # 90 — too long
```

**Tip:** Write the description as a verb phrase: "Assess X from Y" or "Rank candidates using Z". The agent harness matches tasks to skills by description semantics, not keyword matching.

---

## Step 3 — Write the Python skill file

Every skill uses exactly this pattern:

```python
import httpx
import os
import json
import uuid
from datetime import datetime, timezone, timedelta

BASE    = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
TOKEN   = os.environ.get("ALT_AGI_API_TOKEN", "")
STRAT   = os.environ.get("ALT_AGI_STRATEGY_ID", "ALT-ORB-01")
ENV     = os.environ.get("ALT_AGI_ENVIRONMENT", "paper")
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

def now() -> str:
    return datetime.now(timezone.utc).isoformat()

def future(hours: int = 4) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()

def get(path: str, **params) -> dict:
    r = httpx.get(f"{BASE}{path}", headers=HEADERS, params=params, timeout=15)
    r.raise_for_status()
    return r.json()

def post(path: str, body: dict) -> dict:
    r = httpx.post(f"{BASE}{path}", json=body, headers=HEADERS, timeout=30)
    r.raise_for_status()
    return r.json()

# Step 1: Check for existing intelligence (skip if already done today)
existing = get(
    "/v1/intelligence",
    typed_output_type="MarketRegimeAssessment",  # replace with your type
    strategy_id=STRAT,
    exclude_expired="true",
)
if existing["items"]:
    print(f"Already have intelligence: {existing['items'][0]['intelligence_id']}")
    # Report and stop

# Step 2: Fetch data via market-data proxy
regime_inputs = get("/v1/market-data/regime-inputs", days=10)

# Step 3: Run analytics
analytics = post("/v1/analytics/market", {
    "spy_returns": regime_inputs.get("spy_returns", []),
    "advance": 1800,
    "decline": 900,
})

# Step 4: Publish intelligence record
intel_id = f"my-skill-{STRAT}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}"
result = post("/v1/intelligence", {
    "intelligence_id": intel_id,
    "producer_run_id": f"my-skill-run-{uuid.uuid4().hex[:8]}",
    "skill_name": "my-skill",
    "skill_version": "1.0.0",
    "model_id": "deterministic",
    "context": {
        "installation_id": "my-install",
        "environment": ENV,
        "strategy_id": STRAT,
        "strategy_version": "1.0.0",
        "session_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "source_type": "PUBLIC_OBSERVATION",  # or PAPER_ACTUAL, LIVE_ACTUAL
    },
    "input_snapshot_ids": [],
    "as_of": now(),
    "valid_until": future(4),
    "status": "COMPLETE",
    "evidence": [{
        "evidence_id": "ev-regime-inputs",
        "source": "YAHOO_FINANCE",
        "source_reference": "/v1/market-data/regime-inputs",
        "observed_at": regime_inputs.get("retrieved_at", now()),
        "available_at": regime_inputs.get("retrieved_at", now()),
        "description": "SPY/QQQ/VIX daily bars from Yahoo Finance",
    }],
    "findings": [{
        "finding": "Your analytical finding here",
        "evidence_ids": ["ev-regime-inputs"],
    }],
    "metrics": {"spy_vol": str(analytics.get("spy_realized_vol_annualized", ""))},
    "typed_output": {
        "direction": "BULLISH",   # your typed output fields
        "volatility": "NORMAL",
        "methodology_id": "my-skill-v1",
        "methodology_version": "1.0.0",
        "evidence_ids": ["ev-regime-inputs"],
    },
    "typed_output_type": "MarketRegimeAssessment",  # or your custom type
    "summary": "Brief human-readable summary of findings",
    "limitations": regime_inputs.get("limitations", []),
})
print(json.dumps(result, indent=2))
```

---

## Step 4 — Publishing a custom typed output type

If your skill produces a new kind of intelligence (not one of the 12 existing types), add it in four steps:

**4a. Add the Pydantic model to `alt_agi/contracts/core.py`:**

```python
class MyCustomAssessment(BaseModel):
    model_config = ConfigDict(frozen=True)

    signal: str                           # e.g. "STRONG_BUY", "HOLD", "AVOID"
    confidence: str                       # decimal string, e.g. "0.82"
    methodology_id: str = "my-custom-v1"
    methodology_version: str = "1.0.0"
    factors: dict[str, str] = Field(default_factory=dict)
    evidence_ids: list[str] = Field(default_factory=list)
```

**4b. Export the JSON Schema:**

```bash
uv run python -m alt_agi.contracts.export_schemas
# → Exported my_custom_assessment.json  hash=abc123def456
# → Exported index.json
```

**4c. Register the validator in `alt_agi/api/intelligence.py`:**

In `_build_validators()`:
```python
from alt_agi.contracts.core import MyCustomAssessment
_TYPED_OUTPUT_VALIDATORS["MyCustomAssessment"] = MyCustomAssessment
```

**4d. Add to the allowed types set:**

In `_VALID_TYPED_OUTPUT_TYPES`:
```python
_VALID_TYPED_OUTPUT_TYPES = {
    ...
    "MyCustomAssessment",  # add your type here
}
```

Restart the service. You can now publish intelligence records with `typed_output_type: "MyCustomAssessment"` and the API will validate the `typed_output` dict against your schema at write time.

---

## Step 5 — Test the skill standalone

Run the Python skill file directly against a local alt-agi instance:

```bash
# Start alt-agi in development mode (no auth required)
ALT_AGI_ENVIRONMENT=development ALT_AGI_API_TOKEN="" uv run alt-agi serve

# In another terminal, run your skill directly
ALT_AGI_API_URL=http://localhost:8090 \
ALT_AGI_API_TOKEN="" \
ALT_AGI_STRATEGY_ID=MY-STRATEGY-01 \
ALT_AGI_ENVIRONMENT=development \
uv run python -I skills/my-skill/my_skill.py
```

**Tip:** The `-I` flag prevents Python from adding the skill directory to `sys.path`, which avoids accidental imports from adjacent files. Always use `python -I` when running skill files directly.

Verify the record was written:

```bash
curl "http://localhost:8090/v1/intelligence?strategy_id=MY-STRATEGY-01&skill_name=my-skill" \
  -H "Authorization: Bearer "
```

---

## Step 6 — Mount the skill into the agent harness (Hermes reference implementation)

Hermes discovers external skills via `skills.external_dirs` in its profile config:

```yaml
# agent-profiles/hermes/my-profile/config.yaml
skills:
  external_dirs:
    - /workspace/skills
```

Bind-mount your skills directory when running Hermes:

```bash
docker run \
  -v $(pwd)/skills:/workspace/skills \
  -e ALT_AGI_API_URL=http://host.docker.internal:8090 \
  -e ALT_AGI_API_TOKEN=your-token \
  -e ALT_AGI_STRATEGY_ID=MY-STRATEGY-01 \
  nousresearch/hermes-agent:stable \
  --profile my-profile
```

Then prompt the agent with a task that matches your skill description:

```
"Run my-skill for strategy MY-STRATEGY-01 and publish the results"
```

The agent harness matches the task to your skill's description, loads `SKILL.md`, and executes the Python code via its `terminal` tool.

---

## Skill naming conventions

Good descriptions for agent skill selection:

| ✓ Good | ✗ Avoid |
|---|---|
| `"Assess market volatility from VIX and realized vol"` | `"Market analysis"` |
| `"Rank ORB candidates by relative volume and ATR"` | `"Rank candidates"` |
| `"Classify earnings catalyst type for a list of symbols"` | `"Research catalysts"` |
| `"Evaluate 20-session performance and generate hypotheses"` | `"Performance evaluation skill"` |

Rules:
1. ≤60 characters — hard limit
2. Start with a verb (Assess, Rank, Classify, Evaluate, Fetch, Compute)
3. Name the domain and the key inputs
4. No "skill" or "tool" in the description — the agent harness knows it's a skill

---

## Existing skill examples

The built-in skills in `skills/` follow these patterns. Read them before writing a new skill:

| Skill | Description | Key pattern |
|---|---|---|
| `market-regime/` | Regime direction, structure, volatility | Analytics → classify → publish |
| `catalyst-research/` | Per-symbol catalyst classification | Parallel SEC + news fetch → classify |
| `opportunity-ranking/` | Contextual candidate ranking | Fetch existing intelligence → rerank |

---

## Next steps

- [Typed Outputs](../concepts/typed-outputs.md) — reference for all 16 typed output schemas your skill can publish
- [Intelligence API](../reference/api/intelligence.md) — intelligence write endpoint details and validation rules
- [Pipeline Setup](pipeline-setup.md) — integrate your skill into the autonomous pipeline
