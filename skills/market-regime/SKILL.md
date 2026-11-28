---
name: market-regime
version: 1.0.0
skill_id: ALT-AGI-SKILL-01
output_type: MarketRegimeAssessment
---

# Skill: market-regime

## Purpose

Analyze broad market conditions to characterize the current regime along three dimensions:
direction (BULLISH/BEARISH/NEUTRAL/UNKNOWN), structure (TRENDING/RANGING/UNKNOWN),
and volatility (LOW/NORMAL/HIGH/UNKNOWN).

This assessment provides context for downstream skills. It does not assert that any
regime is profitable for ALT-ORB-01 without strategy-specific quantitative evidence.

## Invocation conditions

- Run once per session before candidate ranking.
- Requires MARKET snapshot with available_at ≤ as_of.
- May also use SESSION snapshot for session date context.

## Required inputs

| Field | Source | Notes |
|---|---|---|
| spy_returns | MARKET snapshot | Daily log returns, 14+ bars preferred |
| qqq_returns | MARKET snapshot | Optional, used for relative strength |
| advance/decline | MARKET snapshot | Optional, used for breadth |
| spy_or_open | MARKET snapshot | OR open for gap calculation |
| prev_close | MARKET snapshot | Prior session close |
| bar_opens/closes | MARKET snapshot | Intraday bars for trend |

## Available tools (implemented)

- `analytics.market.realized_volatility_annualized` — 14-day annualized vol
- `analytics.market.relative_strength` — QQQ vs SPY
- `analytics.market.opening_gap` — today's gap %
- `analytics.market.market_breadth` — advance/decline ratio
- `analytics.market.intraday_trend` — bar-level trend direction and consistency
- `analytics.technical.atr` — ATR for volatility classification
- `analytics.technical.rsi` — RSI for momentum
- `API: POST /v1/analytics/market` — computes all market features

## Deterministic analytical procedure

1. Load MARKET snapshot with observed_at ≤ as_of.
2. Compute annualized realized volatility from SPY returns.
   - Classify: vol < 0.12 → LOW, 0.12–0.25 → NORMAL, > 0.25 → HIGH, missing → UNKNOWN.
3. Compute opening gap from prev_close and spy_or_open.
   - Gap > +1% → BULLISH signal; gap < -1% → BEARISH signal.
4. Compute intraday trend direction and consistency from bar data.
   - consistency ≥ 0.65 and direction UP → TRENDING BULLISH.
   - consistency ≥ 0.65 and direction DOWN → TRENDING BEARISH.
   - Otherwise → RANGING.
5. Compute advance/decline ratio.
   - AD ratio > 2.0 → BULLISH breadth; < 0.5 → BEARISH breadth; else NEUTRAL.
6. Aggregate: simple majority vote across available signals for direction and structure.
   - Tie or missing majority → UNKNOWN.
7. Publish MarketRegimeAssessment with all quantitative features and evidence references.

## Evidence requirements

- Each quantitative input must be listed as an EvidenceEntry with observed_at.
- Evidence observed_at must not be after as_of.
- Synthetic fixture evidence must include source_type=SYNTHETIC_FIXTURE.

## Structured output contract

```json
{
  "direction": "BULLISH | BEARISH | NEUTRAL | UNKNOWN",
  "structure": "TRENDING | RANGING | UNKNOWN",
  "volatility": "LOW | NORMAL | HIGH | UNKNOWN",
  "methodology_id": "market-regime-v1",
  "methodology_version": "1.0.0",
  "observation_window_days": 14,
  "quantitative_features": {
    "realized_vol_annualized": "0.142",
    "opening_gap_pct": "0.0029",
    "ad_ratio": "1.8",
    "intraday_direction": "UP",
    "intraday_consistency": "0.72"
  },
  "evidence_ids": ["ev-mkt-001", "ev-mkt-002"]
}
```

## Missing-data handling

- Missing SPY returns → volatility=UNKNOWN, structure=UNKNOWN.
- Missing AD data → breadth signal excluded from vote.
- Missing gap data → gap signal excluded from vote.
- Fewer than 2 signals → direction=UNKNOWN.

## Limitations

- Uses public market data observations only. No real-time feed entitlement assumed.
- Does not assert regime causes strategy profitability — that requires experiment evidence.
- SPY/QQQ data may have publication delay; available_at tracks this.

## Validated example

See `examples/market_regime_fixture.json` for a complete synthetic example record
using session_date=2026-01-01 and source_type=SYNTHETIC_FIXTURE.
