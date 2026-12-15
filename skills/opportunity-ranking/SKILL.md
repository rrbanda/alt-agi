---
name: opportunity-ranking
description: "Rank frozen strategy candidates by contextual features"
version: 2.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, ranking, candidates, contextual-ranking, ORB]
    category: finance
    related_skills: [market-regime, catalyst-research, quantitative-research]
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

# Opportunity Ranking

Produce a deterministic contextual ranking of the frozen strategy candidate set. Ranking combines:

A. **Deterministic market features** (RVOL, OR volume, ATR — computed from the frozen CANDIDATES snapshot).
B. **Agent-derived contextual features** (catalyst classification from the catalyst-research skill,
   stored as typed intelligence evidence).

The final ranked list preserves baseline ranks and individual feature contributions for auditability.
No new symbols are introduced; no candidates are silently removed.

**Ranking weights are fixture examples unless a validated `experiment_result_id` is referenced.
Do not assert that any ranking method is profitable.**

**All data access goes through the alt-agi REST API. Never write raw SQL or DuckDB queries.**

## When to Use

Load when:
- The CANDIDATES snapshot is frozen and market regime / catalyst research are complete.
- Asked to rank candidates, prioritize ORB entries, or produce today's CandidateRanking.

Skip when:
- No CANDIDATES snapshot exists for today's session.
- Already ran this session and a valid CandidateRanking exists matching the
  current candidate_content_digest.

## Prerequisites

- A frozen CANDIDATES snapshot in the intelligence store.
- MarketRegimeAssessment intelligence (from market-regime skill) — optional but preferred;
  skill proceeds without it, with regime_context=UNKNOWN.
- CatalystAssessment intelligence (from catalyst-research skill) — optional;
  catalyst_boost is 0 when absent.

## Available REST Endpoints

| REST Endpoint | Purpose |
|---|---|
| `GET /v1/snapshots` | Find today's CANDIDATES snapshot |
| `GET /v1/snapshots/{id}` | Load candidate list with OR data |
| `GET /v1/intelligence` | Retrieve MarketRegimeAssessment and CatalystAssessment |
| `POST /v1/analytics/ranking` | Run deterministic weighted scoring |
| `POST /v1/intelligence` | Store the final CandidateRanking |

## Procedure

### 1. Load CANDIDATES snapshot
```python
import httpx, os, json
BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
HEADERS = {"Authorization": f"Bearer {os.environ.get('ALT_AGI_API_TOKEN','')}",
           "Content-Type": "application/json"}
strategy_id = os.environ.get("ALT_AGI_STRATEGY_ID", "ALT-ORB-01")

r = httpx.get(f"{BASE}/v1/snapshots",
              params={"snapshot_type": "CANDIDATES", "strategy_id": strategy_id},
              headers=HEADERS, timeout=15)
snapshot = r.json().get("items", [{}])[0]
candidate_content_digest = snapshot.get("content_digest", "")
```
Verify `candidate_content_digest` matches any previously published ranking to detect stale inputs.

### 2. Retrieve contextual intelligence
```python
r_regime = httpx.get(f"{BASE}/v1/intelligence",
                     params={"typed_output_type": "MarketRegimeAssessment",
                             "strategy_id": strategy_id, "exclude_expired": "true"},
                     headers=HEADERS, timeout=15)
r_catalyst = httpx.get(f"{BASE}/v1/intelligence",
                       params={"typed_output_type": "CatalystAssessment",
                               "strategy_id": strategy_id, "exclude_expired": "true"},
                       headers=HEADERS, timeout=15)
regime_record = r_regime.json().get("items", [None])[0]
catalyst_record = r_catalyst.json().get("items", [None])[0]
```

### 3. Extract features per candidate

For each candidate from the snapshot payload:
- `relative_volume`: from CANDIDATES snapshot OR data.
- `or_volume`: opening-range volume from OR data.
- `atr_inverted`: negative ATR (lower ATR = less per-share sizing risk).
- `catalyst_boost` (**agent-derived contextual feature**):
  - +0.15 for CONFIRMED catalyst (must cite CatalystAssessment evidence_id)
  - +0.05 for UNVERIFIED catalyst with corroborating news
  - 0 when catalyst_status=NONE_FOUND, CONFLICTING, or UNKNOWN
  - **CONFLICTING status (earnings within 2 days) → catalyst_boost=0 AND note in findings**
  - Do not invent catalyst boosts without CatalystAssessment evidence.

### 4. Call `POST /v1/analytics/ranking`
```python
candidates_with_features = [
    {
        "symbol": c["symbol"],
        "baseline_rank": c["baseline_rank"],
        "relative_volume": c.get("relative_volume", 0),
        "or_volume": c.get("or_volume", 0),
        "atr": c.get("atr", 0),
        "catalyst_boost": catalyst_boost_per_symbol.get(c["symbol"], 0),
    }
    for c in eligible_candidates  # static_eligible=True only
]
r = httpx.post(f"{BASE}/v1/analytics/ranking",
               json={
                   "candidates": candidates_with_features,
                   "weights": {
                       "relative_volume": "1.0",
                       "or_volume": "0.5",
                       "atr_inverted": "0.3",
                       "catalyst_boost": "0.2",
                   }
               },
               headers=HEADERS, timeout=15)
rankings = r.json()
```

### 5. Verify completeness
Confirm all static_eligible candidates appear in the output, no new symbols were added,
rankings are 1..N contiguous.

### 6. Publish intelligence
```python
from datetime import datetime, timezone, timedelta
now = datetime.now(timezone.utc).isoformat()
future = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()

r = httpx.post(f"{BASE}/v1/intelligence",
               json={
                   "intelligence_id": f"ranking-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}",
                   "skill_name": "opportunity-ranking",
                   "skill_version": "1.1.0",
                   "typed_output": {
                       "candidate_snapshot_id": snapshot["snapshot_id"],
                       "candidate_content_digest": candidate_content_digest,
                       "ranking_method_id": "weighted-score-v1",
                       "ranking_method_version": "1.0.0",
                       "feature_definition_version": "1.0.0",
                       "completeness": "COMPLETE",
                       "rankings": rankings["rankings"],
                   },
                   "typed_output_type": "CandidateRanking",
                   # ... full record fields
               },
               headers=HEADERS, timeout=30)
```

## Demonstrating AI Contribution

Changing the catalyst_boost for a candidate (supported by CatalystAssessment evidence) **changes
the contextual ranking even when mathematical inputs (RVOL, OR volume, ATR) are identical**:

- Baseline (no catalyst): rank by RVOL/volume/ATR only.
- With CONFIRMED catalyst on NVDA: NVDA's contextual_rank rises relative to AAPL even if AAPL has
  higher RVOL — the agent's research changes the output.

## Missing-Data Behavior

- Missing RVOL → feature scored as 0.5 (neutral); limitation documented.
- No CatalystAssessment → catalyst_boost=0 for all; limitation documented.
- Zero eligible candidates → completeness=INSUFFICIENT; status=INSUFFICIENT_DATA.

## Reasoning Discipline

**Inference labelling:** "NVDA has catalyst_boost=0.15 based on CatalystAssessment evidence_id
ev-nvda-8k (observation). Its contextual_rank of 1 (up from baseline 3) reflects this boost in
the weighted score (classification). Whether this contextual rank improves trade outcome is an
inference — the ranking is a prioritization tool, not a prediction."

**Catalyst boost discipline:** Any non-zero catalyst_boost must cite a specific CatalystAssessment
evidence_id. "catalyst_boost=0.15 for NVDA, sourced from ev-nvda-8k (CONFIRMED 8-K earnings,
accession 0001234567-26-123456)." Zero boost = no evidence found.

**Fixture weights caveat:** State explicitly: "Weights {relative_volume:1.0, or_volume:0.5,
atr_inverted:0.3, catalyst_boost:0.2} are fixture defaults with no validated experiment backing.
The ranking reflects these weights as of this run; their predictive value is unproven."

**Report structure:** "NVDA ranked 1st contextually (baseline 3rd) due to CONFIRMED earnings
catalyst. AAPL ranked 2nd (baseline 1st) with no catalyst. TSLA ranked 3rd. No symbols added or
removed. catalyst_boost=0 for 3 of 5 candidates."

## Pitfalls

- Do not sort candidates and claim this changes the order of asynchronous breakout events —
  market events are independent of the ranked list.
- Do not invent catalyst boosts without evidence in a CatalystAssessment record.
- Do not use fixture weights in production without a validated experiment_result_id.

## Limitations

- Ranking determines priority context, not entry eligibility (backend owns that).
- Catalyst boost is proportional to evidence quality, not a proven alpha source.
- Fixture weights ({relative_volume:1.0, ...}) are for labeled fixture use only.
