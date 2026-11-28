---
name: market-regime
description: "Analyze broad market conditions (direction, structure, volatility) for ALT-ORB-01 session context. Load this skill when asked to assess market regime, characterize today's market, or provide context before ranking ORB candidates."
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, market-analysis, volatility, breadth, opening-range, ALT-ORB-01]
    category: finance
    related_skills: [catalyst-research, opportunity-ranking]
---

# Market Regime Assessment

Characterize the current broad market session along three dimensions: direction
(BULLISH/BEARISH/NEUTRAL/UNKNOWN), structure (TRENDING/RANGING/UNKNOWN), and
volatility (LOW/NORMAL/HIGH/UNKNOWN). Publish a typed `MarketRegimeAssessment`
to the intelligence store. This record is consumed by opportunity-ranking and
strategy-optimization skills.

**This skill does not assert that any regime is profitable for ALT-ORB-01 without
strategy-specific quantitative evidence from the quantitative-research skill.**

## When to Use

Load this skill when:
- The session has opened and a MARKET snapshot is available.
- Asked to characterize today's market before candidate ranking.
- Running a pre-session intelligence workflow for ALT-ORB-01.
- The opportunity-ranking skill requests market context.

Skip when:
- No MARKET snapshot exists or quality is UNAVAILABLE.
- Already run this session and a valid (non-expired) MarketRegimeAssessment exists.

## Prerequisites

- A MARKET snapshot published to the intelligence store for today's session.
- MCP server `alt-agi` configured and reachable (provides tools below).

## Available Tools

| MCP Tool | Purpose |
|---|---|
| `mcp_alt_agi_calculate_market_analytics` | Compute gap, realized vol, breadth, intraday trend |
| `mcp_alt_agi_get_snapshot` | Retrieve a source snapshot by ID |
| `mcp_alt_agi_list_snapshots` | Find MARKET snapshot for today's session |
| `mcp_alt_agi_publish_intelligence` | Store the final typed MarketRegimeAssessment |
| `mcp_alt_agi_list_intelligence` | Check if assessment already exists for session |

## Procedure

1. **Check for existing record** — call `mcp_alt_agi_list_intelligence` with
   `typed_output_type=MarketRegimeAssessment` and `session_date=<today>`. If a
   valid non-expired record exists, report it and stop.

2. **Load MARKET snapshot** — call `mcp_alt_agi_list_snapshots` with
   `snapshot_type=MARKET`. Retrieve the most recent one for today's session.
   If none exists or quality is UNAVAILABLE, publish `status=INSUFFICIENT_DATA`.

3. **Run market analytics** — call `mcp_alt_agi_calculate_market_analytics`
   with the snapshot payload fields: `spy_returns`, `advance`, `decline`,
   `or_open`, `prev_close`, `bar_opens`, `bar_closes`.

4. **Classify regime dimensions** from the returned metrics:
   - Volatility: realized_vol < 0.12 → LOW; 0.12–0.25 → NORMAL; > 0.25 → HIGH; missing → UNKNOWN.
   - Gap signal: gap > +1% → BULLISH; gap < −1% → BEARISH; else NEUTRAL.
   - Intraday trend: consistency ≥ 0.65 and direction UP → TRENDING BULLISH;
     consistency ≥ 0.65 and direction DOWN → TRENDING BEARISH; else RANGING.
   - Breadth: AD ratio > 2.0 → BULLISH; < 0.5 → BEARISH; else NEUTRAL.
   - **Aggregate**: majority vote over available signals. Tie or < 2 signals → UNKNOWN.

5. **Build evidence list** — record each data input as an EvidenceEntry with
   `observed_at` from the snapshot and `source_reference` = snapshot_id.

6. **Publish intelligence** — call `mcp_alt_agi_publish_intelligence` with:
   - `skill_name`: `market-regime`
   - `typed_output_type`: `MarketRegimeAssessment`
   - `status`: COMPLETE or INSUFFICIENT_DATA
   - All quantitative features, evidence IDs, and limitations.

## Evidence Requirements

- Each quantitative input must appear in the evidence list with its `observed_at`.
- `observed_at` must not be after `as_of`.
- Synthetic fixture evidence must carry `source_type=SYNTHETIC_FIXTURE`.

## Missing-Data Behavior

- Missing SPY returns → volatility=UNKNOWN, structure=UNKNOWN.
- Missing AD data → breadth signal excluded from vote.
- Missing gap data → gap signal excluded from vote.
- Fewer than 2 signals available → direction=UNKNOWN; publish INSUFFICIENT_DATA.

## Limitations

- Uses public market data only. No real-time SIP entitlement assumed.
- Does not assert regime profitability for ALT-ORB-01 — that requires experiment evidence.
- SPY/QQQ data may have publication delay; `available_at` captures this.
- Synthetic fixture inputs are isolated from operational consumption.
