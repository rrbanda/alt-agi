---
name: opportunity-ranking
description: "Produce a deterministic contextual ranking of frozen ALT-ORB-01 strategy candidates, incorporating market regime and catalyst intelligence. Load when asked to rank candidates, prioritize ORB candidates, or produce a CandidateRanking for today's session."
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, ranking, candidates, ALT-ORB-01, contextual-ranking, ORB]
    category: finance
    related_skills: [market-regime, catalyst-research, quantitative-research]
---

# Opportunity Ranking

Produce a deterministic contextual ranking of the frozen ALT-ORB-01 strategy
candidate set. Ranking combines:

A. **Deterministic market features** (RVOL, OR volume, ATR — computed from
   the frozen CANDIDATES snapshot).
B. **Agent-derived contextual features** (catalyst classification from the
   catalyst-research skill, stored as typed intelligence evidence).

The final ranked list preserves baseline ranks and individual feature
contributions for auditability. No new symbols are introduced; no candidates
are silently removed.

**Ranking weights are fixture examples unless a validated `experiment_result_id`
is referenced. Do not assert that any ranking method is profitable.**

## When to Use

Load this skill when:
- The CANDIDATES snapshot is frozen and market regime / catalyst research are complete.
- Asked to rank candidates, prioritize ORB entries, or produce today's CandidateRanking.
- Integrating intelligence-adjusted allocation for the reference consumer.

Skip when:
- No CANDIDATES snapshot exists for today's session.
- Already ran this session and a valid CandidateRanking exists matching the
  current candidate_content_digest.

## Prerequisites

- A frozen CANDIDATES snapshot in the intelligence store.
- MarketRegimeAssessment intelligence (from market-regime skill) — optional but
  preferred; skill proceeds without it, with regime_context=UNKNOWN.
- CatalystAssessment intelligence (from catalyst-research skill) — optional;
  catalyst boost is 0 when absent.

## Available Tools

| MCP Tool | Purpose |
|---|---|
| `httpx call to /v1/list_snapshots` | Find today's CANDIDATES snapshot |
| `httpx call to /v1/get_snapshot` | Load candidate list with OR data |
| `httpx call to /v1/list_intelligence` | Retrieve existing MarketRegimeAssessment and CatalystAssessment |
| `httpx call to /v1/calculate_ranking` | Run deterministic weighted scoring |
| `httpx call to /v1/publish_intelligence` | Store the final CandidateRanking |

## Procedure

1. **Load CANDIDATES snapshot** — call `httpx call to /v1/list_snapshots` with
   `snapshot_type=CANDIDATES`. Verify `candidate_content_digest` matches any
   previously published ranking to detect stale inputs.

2. **Retrieve contextual intelligence**:
   - `httpx call to /v1/list_intelligence` for `typed_output_type=MarketRegimeAssessment`
   - `httpx call to /v1/list_intelligence` for `typed_output_type=CatalystAssessment`

3. **Extract features per candidate**:
   - `relative_volume`: from CANDIDATES snapshot OR data.
   - `or_volume`: opening-range volume from OR data.
   - `atr_inverted`: negative ATR (lower ATR = less per-share sizing risk).
   - `catalyst_boost` (**agent-derived contextual feature**): add +0.15 for
     CONFIRMED catalyst, +0.05 for UNVERIFIED catalyst with corroborating news,
     0 otherwise. This feature is sourced from the CatalystAssessment evidence;
     document the evidence_id that supports each non-zero contribution.
     Do not invent catalyst boosts without CatalystAssessment evidence.

4. **Call `httpx call to /v1/calculate_ranking`** with:
   - candidates list (all static_eligible=True entries from snapshot)
   - feature values including catalyst_boost
   - weights (fixture defaults unless a validated experiment_result_id exists):
     `{relative_volume: 1.0, or_volume: 0.5, atr_inverted: 0.3, catalyst_boost: 0.2}`

5. **Verify completeness** — confirm all static_eligible candidates appear in
   the output, no new symbols were added, rankings are 1..N.

6. **Publish intelligence** — call `httpx call to /v1/publish_intelligence` with:
   - `skill_name`: `opportunity-ranking`
   - `typed_output_type`: `CandidateRanking`
   - `candidate_snapshot_id` and `candidate_content_digest` from the snapshot
   - Full rankings with per-entry evidence_ids (must reference CatalystAssessment
     evidence for any non-zero catalyst_boost)

## Demonstrating AI Contribution

Changing the catalyst_boost for a candidate (supported by CatalystAssessment
evidence) **changes the contextual ranking even when the mathematical inputs
(RVOL, OR volume, ATR) are identical**. This demonstrates that the agent's
research contributes something beyond the existing mathematical strategy:

- Baseline (no catalyst): rank by RVOL/volume/ATR only.
- With CONFIRMED catalyst on NVDA: NVDA's contextual_rank rises relative to
  AAPL even if AAPL has higher RVOL — the agent's research changes the output.

## Missing-Data Behavior

- Missing RVOL → feature scored as 0.5 (neutral); limitation documented.
- No CatalystAssessment → catalyst_boost=0 for all; limitation documented.
- Zero eligible candidates → completeness=INSUFFICIENT; status=INSUFFICIENT_DATA.

## Pitfalls

- Do not sort candidates and claim this changes the order of asynchronous
  breakout events — market events are independent of the ranked list.
- Do not invent catalyst boosts without evidence in a CatalystAssessment record.
- Do not use fixture weights in production without a validated experiment_result_id.

## Limitations

- Ranking determines priority context, not entry eligibility (backend owns that).
- Catalyst boost is proportional to evidence quality, not a proven alpha source.
- Fixture weights (`{relative_volume:1.0, ...}`) are for labeled fixture use only.
