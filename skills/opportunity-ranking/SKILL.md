---
name: opportunity-ranking
version: 1.0.0
skill_id: ALT-AGI-SKILL-03
output_type: CandidateRanking
---

# Skill: opportunity-ranking

## Purpose

Produce a deterministic contextual ranking of the frozen strategy candidate set.
Preserves each candidate's baseline rank and individual feature contributions.
Does not introduce unknown symbols or silently remove candidates.
Production ranking weights must reference a named experiment result.

## Invocation conditions

- Run after CANDIDATES snapshot is frozen and catalyst-research is complete.
- Requires CANDIDATES snapshot, optionally MARKET regime intelligence.

## Required inputs

| Field | Source | Notes |
|---|---|---|
| candidate_snapshot_id | CANDIDATES snapshot | Must exist in intelligence store |
| candidate_content_digest | CANDIDATES snapshot | For reproducibility verification |
| market_regime | MarketRegimeAssessment intel | Optional context |
| catalyst_items | CatalystAssessment intel | Optional per-symbol adjustment |
| weights | Config / experiment | Named, versioned feature weights |

## Available tools (implemented)

- `analytics.ranking.rank_candidates` — deterministic weighted scoring
- `analytics.ranking.min_max_normalize` — feature normalization
- `analytics.ranking.feature_contributions` — per-feature contribution
- `API: POST /v1/analytics/ranking` — full ranking pipeline

## Deterministic analytical procedure

1. Load CANDIDATES snapshot; verify candidate_content_digest matches stored digest.
2. For each statically eligible candidate, extract features:
   - relative_volume: from OR snapshot (normalized 0–1, higher=better)
   - or_volume: raw OR volume (normalized 0–1, higher=better)
   - atr_inverted: negative ATR (normalized, lower ATR = less sizing risk)
   - catalyst_boost: +0.1 per CONFIRMED catalyst, 0 otherwise (evidence required)
3. Apply min-max normalization per feature across the candidate set.
4. Compute weighted score = Σ(weight_i × normalized_feature_i).
5. Sort descending score; resolve ties by baseline_rank ascending.
6. Assign contextual_rank 1..N.
7. Verify: all static_eligible candidates appear in output; no new symbols.
8. Publish CandidateRanking with candidate_snapshot_id and content_digest.

NOTE: Default weights below are for labeled fixture use only.
Production weights must reference a validated experiment_result_id.

Fixture weights (example only, NOT for production use):
  relative_volume: 1.0
  or_volume: 0.5
  atr_inverted: 0.3
  catalyst_boost: 0.2

## Evidence requirements

- Each ranking entry must list evidence_ids for all features used.
- Catalyst boost requires catalyst evidence reference.
- Market regime used as qualitative context, not a numeric feature.

## Structured output contract

```json
{
  "candidate_snapshot_id": "fixture-candidates-2026-01-01",
  "candidate_content_digest": "abc123...",
  "ranking_method_id": "contextual-rvol-v1",
  "ranking_method_version": "1.0.0",
  "feature_definition_version": "1.0.0",
  "completeness": "COMPLETE",
  "rankings": [
    {
      "symbol": "AAPL",
      "baseline_rank": 1,
      "contextual_rank": 1,
      "feature_contributions": {"relative_volume": 0.42, "or_volume": 0.28},
      "evidence_ids": ["ev-cand-001"]
    }
  ]
}
```

## Missing-data handling

- Missing feature value → feature scored as 0.5 (neutral normalized); limitation noted.
- Candidate with missing OR data → included with neutral score; limitation noted.
- Zero candidates → completeness=INSUFFICIENT; status=INSUFFICIENT_DATA.

## Limitations

- Rankings are deterministic given identical inputs but do NOT predict entry order.
  Breakout events are asynchronous; a higher-ranked candidate may not trigger first.
- Rankings use fixture weights unless a validated experiment_result_id is referenced.
- Catalyst boost is proportional to evidence quality, not a proven alpha source.
