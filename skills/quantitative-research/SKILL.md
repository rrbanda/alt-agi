---
name: quantitative-research
version: 1.0.0
skill_id: ALT-AGI-SKILL-08
output_type: ExperimentResult
---

# Skill: quantitative-research

## Purpose

Evaluate actual baseline and variant result datasets to determine whether a hypothesis
is supported by evidence. Returns INSUFFICIENT_DATA when evidence is inadequate.
Does NOT invent replay results.

## Invocation conditions

- Run only after experiment specification exists (POST /v1/experiments).
- Requires actual baseline and variant result datasets — not approximations.

## Required inputs

| Field | Source | Notes |
|---|---|---|
| experiment_id | ExperimentSpecification | Must exist in intelligence store |
| baseline_results | Backend replay output | Typed, labeled BAR_MODELED or PAPER_ACTUAL |
| variant_results | Backend replay output | Same source type as baseline |
| session_coverage | Experiment spec | Required evaluation periods |
| transaction_cost_assumptions | Experiment spec | From cost reserve definition |

## Available tools (implemented)

- `analytics.research.compare_experiments` — metric-by-metric comparison
- `analytics.research.validate_evaluation_period` — period adequacy check
- `analytics.research.validate_point_in_time` — lookahead bias check
- `analytics.research.assess_limitations` — limitation documentation
- `analytics.performance.trade_statistics` — per-dataset statistics
- `API: POST /v1/experiments/{id}/results` — publish results

## Deterministic analytical procedure

1. Load ExperimentSpecification from intelligence store.
2. Verify baseline and variant datasets:
   - Equivalent opportunity sets (same candidate universe).
   - Equivalent starting capital.
   - Equivalent data feeds.
   - Equivalent transaction cost assumptions.
   - Chronological order preserved.
3. Validate evaluation period: ≥ 20 sessions; check adequacy.
4. Validate point-in-time: no signal uses data unavailable at signal time.
5. Compute per-dataset statistics using analytics.performance.trade_statistics.
6. Compute metric comparison using analytics.research.compare_experiments.
7. Check acceptance criteria from ExperimentSpecification.
8. Document limitations: BAR_MODELED, VOLUME_APPROXIMATED, NO_INTRADAY_CAPITAL_REUSE.
9. Set acceptance_met=null if sample is insufficient; True/False otherwise.
10. Publish ExperimentResult via POST /v1/experiments/{id}/results.

## Evidence requirements

- Cite dataset source, session range, and trade count for both baseline and variant.
- Each limitation must be explicitly listed.
- Do not label BAR_MODELED results as equivalent to PAPER_ACTUAL.

## Structured output contract

```json
{
  "result_id": "res-rvol-rank-001",
  "experiment_id": "exp-rvol-rank-001",
  "source_type": "HISTORICAL_REPLAY",
  "baseline_metrics": {"win_rate": 0.42, "expectancy_gross": 18.50, "max_drawdown": 0.072},
  "variant_metrics": {"win_rate": 0.47, "expectancy_gross": 23.10, "max_drawdown": 0.068},
  "comparison": {
    "win_rate": {"direction": "IMPROVED", "absolute_diff": 0.05},
    "expectancy_gross": {"direction": "IMPROVED", "absolute_diff": 4.60},
    "max_drawdown": {"direction": "IMPROVED", "absolute_diff": -0.004}
  },
  "limitations": [
    "BAR_MODELED: fills use next-bar open",
    "VOLUME_APPROXIMATED: 3% of daily volume",
    "NO_INTRADAY_CAPITAL_REUSE"
  ],
  "acceptance_met": null
}
```

## Missing-data handling

- Missing variant data → status=INSUFFICIENT_DATA; no comparison published.
- Fewer than 20 baseline sessions → acceptance_met=null; limitation documented.
- Non-equivalent datasets → reject with explicit incompatibility reason.

## Limitations

- BAR_MODELED replay limitations (from backend orb_replay.py, commit d3c53dd):
  1. Fills use next-bar open (conservative fill proxy).
  2. Opening-range volume approximated as 3% of daily volume.
  3. No intra-session capital reuse after modeled exits.
- These limitations mean replay results are exploratory, not conclusive evidence
  for activating an intelligence policy in production.
- In-sample results require held-out validation before activation.
- Multiple testing inflates false discovery rate; Bonferroni correction recommended.
