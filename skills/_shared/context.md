# Shared Context — ALT-AGI Skill Library

## Strategy identity

- Strategy: ALT-ORB-01
- Version: 1.0.0
- Description: Autonomous long-only intraday Opening Range Breakout
- Opening range: 09:30–09:35 ET
- Candidates: top-20 by relative volume (≥1.0x 14-day average)
- Entry: breakout above OR high with limit chase (d=0.25×ATR)
- Stop: 0.10×ATR below OR low
- Risk per trade: 0.25% of equity
- Max portfolio risk: 2.0% of equity
- Entry cutoff: 30 min before close
- EOD liquidation: 15 min before close
- Feed: IEX (paper) or SIP

## Replay limitations (backend orb_replay.py, commit d3c53dd)

1. BAR_MODELED: fills use next-bar open as conservative fill proxy
2. VOLUME_APPROXIMATED: OR volume estimated as 3% of daily volume
3. NO_INTRADAY_CAPITAL_REUSE: capital released by intraday stops not reallocated within-session

These limitations must be documented whenever replay results are cited.

## Intelligence protocol

All skill outputs must conform to the IntelligenceRecord envelope (schema_version=v1).
Evidence must be referenced by evidence_id from the evidence list.
No LLM is required or assumed by any skill's deterministic procedure.
