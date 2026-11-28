---
name: portfolio-analysis
version: 1.0.0
skill_id: ALT-AGI-SKILL-04
output_type: PortfolioContext
---

# Skill: portfolio-analysis

## Purpose

Analyze account versus strategy exposure, position concentration, sector concentration,
available cash commitments, and known portfolio risk. Does not classify unknown
protection coverage as zero risk.

## Invocation conditions

- Run once per session before entry decisions.
- Requires PORTFOLIO snapshot with available_at ≤ as_of.

## Required inputs

| Field | Source | Notes |
|---|---|---|
| account_equity | PORTFOLIO snapshot | May be null — PARTIAL quality |
| positions | PORTFOLIO snapshot | strategy_owned flag distinguishes strategy from other |
| pending_commitments | PORTFOLIO snapshot | Do not double-count |
| protection_coverage | PORTFOLIO snapshot | null = unknown, not zero |
| sector_map | Config / research | Symbol → sector classification |

## Available tools (implemented)

- `analytics.portfolio.gross_exposure` — sum of |notional|
- `analytics.portfolio.net_exposure` — long - short notional
- `analytics.portfolio.position_weights` — symbol → equity fraction
- `analytics.portfolio.sector_weights` — sector → aggregate weight
- `analytics.portfolio.max_concentration` — largest single position weight
- `analytics.portfolio.return_correlation` — pairwise Pearson correlation
- `API: POST /v1/analytics/portfolio` — full portfolio analytics pipeline

## Deterministic analytical procedure

1. Load PORTFOLIO snapshot; verify strategy_owned flags.
2. Separate strategy positions from unrelated holdings.
3. Compute gross and net exposure for strategy positions only.
4. Compute position weights relative to account_equity.
5. Compute sector weights using provided sector_map.
6. Flag max_concentration exceeding 20% (ALT-ORB-01 max_symbol_notional_pct).
7. Compute available cash = cash - pending_commitments (do not double-count).
8. Document protection_coverage as null if unavailable — never coerce to 0.
9. Publish PortfolioContext.

## Evidence requirements

- Cite PORTFOLIO snapshot_id as primary evidence.
- Note completeness=PARTIAL if any fields are null.

## Structured output contract

```json
{
  "account_equity": "100000.00",
  "strategy_exposure": "25000.00",
  "strategy_exposure_pct": "0.25",
  "cash_available": "75000.00",
  "pending_commitments": "0.00",
  "position_count": 1,
  "max_concentration_pct": "0.25",
  "sector_weights": {"Technology": "0.25"},
  "completeness": "PARTIAL"
}
```

## Missing-data handling

- Null account_equity → strategy_exposure_pct=null; note limitation.
- Unknown protection → protection_coverage remains null in output.
- Missing sector map entry → sector labeled "UNKNOWN".

## Limitations

- Does not assume entire broker account belongs to ALT-ORB-01.
- Protection coverage unknown does NOT imply unprotected.
- Sector classification depends on externally supplied sector_map accuracy.
