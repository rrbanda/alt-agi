---
name: portfolio-analysis
description: "Analyze ALT-ORB-01 account exposure, position concentration, sector weights, and available capital. Load when asked to assess portfolio risk, check concentration, or publish portfolio context for the current session."
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, portfolio, exposure, concentration, ALT-ORB-01, risk]
    category: finance
    related_skills: [execution-analysis, performance-evaluation]
---

# Portfolio Analysis

Analyze the ALT-ORB-01 strategy's current account exposure, position
concentration, sector weights, and available capital commitments. Publish a
typed `PortfolioContext` to the intelligence store.

**Unknown protection coverage remains unknown — it is never classified as zero
risk. The entire broker account is not assumed to belong to ALT-ORB-01.**

## When to Use

Load this skill when:
- A PORTFOLIO snapshot is available and execution decisions require context.
- Asked to assess current portfolio risk, concentration, or available capital.
- Running post-session intelligence workflow alongside execution-analysis.

Skip when:
- No PORTFOLIO snapshot exists for today's session.
- Already ran and a valid PortfolioContext exists for this session.

## Prerequisites

- A PORTFOLIO snapshot in the intelligence store with strategy_owned flags set.
- Optional: sector classification data (may be absent; unknown sector → 'UNKNOWN').

## Available Tools

| MCP Tool | Purpose |
|---|---|
| `httpx call to /v1/list_snapshots` | Find PORTFOLIO snapshot |
| `httpx call to /v1/get_snapshot` | Load positions and account metrics |
| `httpx call to /v1/calculate_portfolio_metrics` | Compute exposure, weights, concentration |
| `httpx call to /v1/publish_intelligence` | Store the final PortfolioContext |

## Procedure

1. **Load PORTFOLIO snapshot** — call `httpx call to /v1/list_snapshots` with
   `snapshot_type=PORTFOLIO`. Load the most recent for today's session.

2. **Separate strategy from unrelated holdings** — use `strategy_owned=True`
   flag. Never conflate unrelated positions with ALT-ORB-01 exposure.

3. **Call `httpx call to /v1/calculate_portfolio_metrics`** with:
   - `positions`: only strategy-owned positions
   - `equity`: account_equity (may be null → PortfolioContext.completeness=PARTIAL)
   - `sectors`: optional symbol → sector classification

4. **Compute available cash** = cash − pending_commitments. Never double-count
   pending commitments.

5. **Document protection coverage as null** if the snapshot field is null —
   do not impute zero.

6. **Flag concentration** exceeding 20% (ALT-ORB-01 max_symbol_notional_pct).

7. **Publish intelligence** — call `httpx call to /v1/publish_intelligence` with:
   - `skill_name`: `portfolio-analysis`
   - `typed_output_type`: `PortfolioContext`
   - completeness=PARTIAL when any field is null

## Missing-Data Behavior

- Null account_equity → strategy_exposure_pct=null; note limitation.
- Unknown protection → protection_coverage remains null in output.
- Missing sector map → sector labeled 'UNKNOWN'.

## Pitfalls

- Do not sum strategy and unrelated holdings into one exposure figure.
- Pending commitments count once — do not deduct from both cash and exposure.
- Null protection coverage ≠ zero protection.

## Limitations

- Does not assume entire broker account belongs to ALT-ORB-01.
- Sector classification accuracy depends on externally supplied sector_map.
