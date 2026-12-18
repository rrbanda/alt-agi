---
title: Typed Outputs
description: All 16 typed output types with field tables — what each means, which skill produces it, and example JSON.
---

# Typed Outputs

Every intelligence record carries a `typed_output` field — a strongly-typed object validated against a Pydantic model at write time. The `typed_output_type` field tells consumers which schema to expect. Schemas are exported as JSON Schema files in `contracts/v1/`.

There are 16 typed output types. Some are produced by the pipeline; some are produced by the agent tier; some are published by backend consumers feeding data back into the intelligence loop.

---

## MarketRegimeAssessment

**Published by:** market-regime skill (deterministic Tier 1 always; agent tier when configured)  
**Use:** read before every session to know whether conditions favor the strategy

| Field | Meaning |
|---|---|
| `direction` | `BULLISH`, `BEARISH`, `NEUTRAL`, or `UNKNOWN` — broad market bias |
| `structure` | `TRENDING` or `RANGING` — price structure determines breakout reliability |
| `volatility` | `LOW`, `NORMAL`, `HIGH`, or `UNKNOWN` — affects position sizing and stop placement |
| `methodology_id` | which assessment method was used (e.g. `"market-regime-v2"`) |
| `observation_window_days` | how many days of data the assessment covers |
| `quantitative_features` | raw inputs: RSI, breadth, ATR, FTD count, etc. |
| `evidence_ids` | links to EvidenceEntry objects in the parent IntelligenceRecord |

```json
{
  "direction": "BULLISH",
  "structure": "TRENDING",
  "volatility": "NORMAL",
  "methodology_id": "market-regime-v2",
  "methodology_version": "2.0.0",
  "observation_window_days": 25,
  "quantitative_features": {
    "spy_rsi_14": 61.4,
    "spy_above_sma50": true,
    "sector_breadth_pct": 0.72,
    "ftd_count_last_25": 3,
    "distribution_day_count": 1
  },
  "evidence_ids": ["ev-spy-20240115", "ev-qqq-20240115"]
}
```

---

## CatalystAssessment

**Published by:** catalyst-research skill (deterministic Tier 1; agent tier)  
**Use:** check before trading a symbol — a negative catalyst on the same day changes the risk profile

| Field | Meaning |
|---|---|
| `catalysts` | list of `CatalystItem` objects, one per symbol researched |

**CatalystItem fields:**

| Field | Meaning |
|---|---|
| `symbol` | ticker |
| `status` | `CONFIRMED`, `UNVERIFIED`, `CONFLICTING`, `NONE_FOUND`, or `UNKNOWN` |
| `category` | `EARNINGS`, `GUIDANCE`, `SEC_FILING`, `REGULATORY`, `MACRO`, `INDUSTRY`, `OTHER` |
| `publication_time` | when the catalyst was published (UTC) |
| `availability_time` | when the pipeline first saw the catalyst |
| `source_reference` | URL or identifier for the source document |
| `factual_summary` | one-sentence description of the catalyst |

```json
{
  "catalysts": [
    {
      "symbol": "NVDA",
      "status": "CONFIRMED",
      "category": "EARNINGS",
      "publication_time": "2024-01-15T06:30:00Z",
      "availability_time": "2024-01-15T06:35:00Z",
      "source_reference": "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=NVDA&type=8-K",
      "factual_summary": "NVDA beat Q4 EPS by $0.28; revenue guidance raised 12% above consensus",
      "evidence_ids": ["ev-nvda-8k-20240115"]
    }
  ]
}
```

---

## CandidateRanking

**Published by:** opportunity-ranking skill (deterministic Tier 1; agent tier)  
**Use:** reorder the candidate list before position sizing; use `contextual_rank` not `baseline_rank`

| Field | Meaning |
|---|---|
| `candidate_snapshot_id` | links back to the CANDIDATES snapshot that was ranked |
| `ranking_method_id` | which ranking algorithm was used |
| `completeness` | `COMPLETE`, `PARTIAL`, or `INSUFFICIENT` — partial when some market data was unavailable |
| `rankings` | list of `RankingEntry` per candidate |

**RankingEntry fields:**

| Field | Meaning |
|---|---|
| `symbol` | ticker |
| `baseline_rank` | rank before intelligence adjustment (from the candidates snapshot) |
| `contextual_rank` | rank after intelligence adjustment — use this |
| `feature_contributions` | how much each factor moved the rank (debugging) |

```json
{
  "candidate_snapshot_id": "snap-cand-20240115",
  "candidate_content_digest": "a3f8...",
  "ranking_method_id": "contextual-v1",
  "ranking_method_version": "1.2.0",
  "feature_definition_version": "1.0",
  "completeness": "COMPLETE",
  "rankings": [
    {
      "symbol": "NVDA",
      "baseline_rank": 3,
      "contextual_rank": 1,
      "feature_contributions": {"catalyst_boost": 0.42, "regime_alignment": 0.28},
      "evidence_ids": ["ev-nvda-20240115"]
    }
  ]
}
```

---

## PortfolioContext

**Published by:** portfolio-context skill (agent tier; or backend consumer feeding back account state)  
**Use:** understand current account exposure before adding new positions

| Field | Meaning |
|---|---|
| `account_equity` | total account value in dollars (Decimal string) |
| `strategy_exposure` | dollar value of positions owned by this strategy |
| `strategy_exposure_pct` | exposure as fraction of equity |
| `cash_available` | uninvested cash |
| `pending_commitments` | unfilled orders × estimated fill price |
| `position_count` | number of open positions |
| `max_concentration_pct` | largest single position as fraction of equity |
| `sector_weights` | dict of sector → weight (e.g. `{"Technology": "0.42"}`) |
| `completeness` | `COMPLETE`, `PARTIAL`, or `UNAVAILABLE` |

```json
{
  "account_equity": "52340.00",
  "strategy_exposure": "18200.00",
  "strategy_exposure_pct": "0.348",
  "cash_available": "34140.00",
  "pending_commitments": "0.00",
  "position_count": 3,
  "max_concentration_pct": "0.12",
  "sector_weights": {"Technology": "0.21", "Energy": "0.08"},
  "completeness": "COMPLETE"
}
```

---

## StrategyProfileRecommendation

**Published by:** strategy-profile skill (agent tier; generated from experiment results)  
**Use:** apply a different strategy configuration when market conditions change

| Field | Meaning |
|---|---|
| `profile_id` | identifier for the recommended configuration profile |
| `profile_version` | version of that profile |
| `profile_config_digest` | SHA-256 of the profile config (tamper detection) |
| `applicability_conditions` | list of conditions under which this profile applies |
| `experiment_result_id` | links to the ExperimentResult that justified this recommendation |
| `rationale` | Agent's reasoning in plain English |

Cannot be published with `status: INSUFFICIENT_DATA` — requires a complete evidence base.

```json
{
  "profile_id": "conservative-ranging",
  "profile_version": "1.0",
  "profile_config_digest": "b9e2...",
  "applicability_conditions": ["structure=RANGING", "volatility=HIGH"],
  "experiment_result_id": "result-exp-003-20240110",
  "evidence_ids": ["ev-regime-20240115"],
  "rationale": "High-volatility ranging markets historically produce 40% more false breakouts; conservative profile reduces max daily loss."
}
```

---

## ExecutionProfileRecommendation

**Published by:** execution-profile skill (agent tier; generated from slippage analysis)  
**Use:** adjust order type, timing, or size limits based on execution quality analysis

Same fields as `StrategyProfileRecommendation`. The distinction is semantic: strategy profiles adjust *what* to trade; execution profiles adjust *how* to execute.

---

## ExperimentSpecification

**Published by:** performance-evaluation skill (agent tier; from hypothesis generation)  
**Use:** track proposed strategy improvements; link results back to this spec

| Field | Meaning |
|---|---|
| `experiment_id` | unique identifier for this experiment |
| `hypothesis` | the testable claim being evaluated |
| `observed_problem` | what performance issue prompted this experiment |
| `proposed_change` | what parameter or logic to modify |
| `expected_mechanism` | why the change should help |
| `acceptance_criteria` | measurable conditions for declaring the experiment successful |
| `out_of_sample_methodology` | how to prevent lookahead bias in evaluation |

```json
{
  "experiment_id": "exp-003",
  "hypothesis": "Adding a 15-min ORB confirmation reduces false breakout entries by 25%",
  "baseline_strategy_id": "ALT-ORB-01",
  "observed_problem": "Win rate dropped from 54% to 41% in ranging markets over 20 sessions",
  "proposed_change": "Require price to hold above OR high for 15 minutes before entry",
  "expected_mechanism": "Filters noise-driven breakouts that revert within the first 15 minutes",
  "acceptance_criteria": ["win_rate >= 0.50 in ranging conditions", "expectancy > 0"],
  "out_of_sample_methodology": "Walk-forward validation on the following month's sessions"
}
```

---

## ExperimentResult

**Published by:** experiment-result skill (after running a backtest or paper validation)  
**Use:** determine whether to promote a proposed change to production

| Field | Meaning |
|---|---|
| `result_id` | unique identifier for this result |
| `experiment_id` | links to ExperimentSpecification |
| `baseline_metrics` | performance of the unchanged strategy |
| `variant_metrics` | performance of the proposed change |
| `comparison` | delta between baseline and variant |
| `acceptance_met` | `true` if acceptance criteria were satisfied, `false` if not, `null` if inconclusive |

---

## IntelligenceConsumptionEvent

**Published by:** the trading backend (ORB worker) — not by alt-agi or the agent tier  
**Use:** audit trail — was intelligence applied, ignored, or used for shadow comparison?

| Field | Meaning |
|---|---|
| `decision_id` | unique ID for this trading decision |
| `intelligence_ids_applied` | which records actually influenced the decision |
| `consumption_result` | `APPLIED`, `SHADOW_ONLY`, `IGNORED`, or `FALLBACK` |
| `baseline_decision` | what the strategy would have done without intelligence |
| `actual_decision` | what the strategy actually did |
| `reason_code` | short string explaining the consumption result |

This record type closes the feedback loop: by recording what intelligence was applied and what decision resulted, the system can later correlate intelligence quality with trading outcomes.

---

## TradeOutcomeFeedback

**Published by:** the trading backend (after position closes)  
**Use:** link actual P&L back to the intelligence decision that influenced it

| Field | Meaning |
|---|---|
| `feedback_id` | unique identifier |
| `decision_id` | links to IntelligenceConsumptionEvent |
| `signal_id` | links to TradeSignal that generated the entry |
| `gross_pnl` / `net_pnl` | actual trade outcome |
| `costs_known` | whether commission and fees are included in net_pnl |
| `outcome_completeness` | `COMPLETE`, `PARTIAL`, or `UNAVAILABLE` |

---

## PremktScanResult

**Published by:** pre-market-scan skill (deterministic; runs before 09:28 ET)  
**Use:** get the gap scanner output before the opening range forms

| Field | Meaning |
|---|---|
| `session_date` | trading date in ET (`YYYY-MM-DD`) |
| `scan_time` | ISO-8601 UTC timestamp of when the scan ran |
| `candidates` | list of `PremktCandidate` objects, each with gap_pct, relative_volume, rank |
| `total_scanned` | how many symbols were evaluated before filtering |

```json
{
  "session_date": "2024-01-15",
  "scan_time": "2024-01-15T14:00:00Z",
  "candidates": [
    {
      "symbol": "NVDA",
      "gap_pct": 4.2,
      "relative_volume": 3.8,
      "close": 476.00,
      "atr": 12.40,
      "rank": 1,
      "static_eligible": true
    }
  ],
  "total_scanned": 847
}
```

---

## PerformanceEvaluation

**Published by:** performance-evaluation skill (deterministic or agent tier; runs post-session)  
**Use:** track strategy health over rolling sessions; detect performance degradation

| Field | Meaning |
|---|---|
| `trade_count` / `win_count` / `loss_count` | session or rolling trade counts |
| `win_rate` | wins / total (Decimal string) |
| `expectancy_gross` | average dollar outcome per trade |
| `profit_factor` | gross wins / gross losses |
| `max_drawdown` | peak-to-trough drawdown (Decimal string) |
| `sortino_ratio` | risk-adjusted return using downside deviation |
| `calmar_ratio` | annualized return / max drawdown |
| `historical_var_95` | 95th percentile single-session loss |
| `information_ratio` | return above benchmark per unit of tracking error |
| `evaluation_period_sessions` | rolling window size |

```json
{
  "trade_count": 24,
  "win_count": 13,
  "loss_count": 10,
  "breakeven_count": 1,
  "win_rate": "0.542",
  "expectancy_gross": "48.30",
  "profit_factor": "1.42",
  "max_drawdown": "-0.038",
  "sortino_ratio": "1.21",
  "calmar_ratio": "0.89",
  "evaluation_period_sessions": 20,
  "methodology_id": "performance-evaluation-v1"
}
```

---

## TradeSignal

**Published by:** opportunity-ranking or signal-generation skill (agent tier)  
**Use:** consume directly in an execution engine — no interpretation of CandidateRanking needed

| Field | Meaning |
|---|---|
| `symbol` | ticker |
| `direction` | `LONG`, `SHORT`, or `FLAT` |
| `entry_price` | limit or market reference price (Decimal string) |
| `stop_loss` | hard stop price (Decimal string) |
| `target_price` | first profit target (Decimal string) |
| `max_size_fraction` | maximum fraction of account equity (e.g. `"0.05"`) |
| `signal_expires_at` | UTC datetime after which this signal is stale |
| `candidate_snapshot_id` | links to the candidates snapshot |
| `ranking_intelligence_id` | links to the CandidateRanking that generated this signal |
| `rationale` | Agent's plain-English justification |

```json
{
  "symbol": "NVDA",
  "direction": "LONG",
  "entry_price": "476.50",
  "stop_loss": "471.20",
  "target_price": "488.00",
  "max_size_fraction": "0.05",
  "signal_expires_at": "2024-01-15T16:00:00Z",
  "candidate_snapshot_id": "snap-cand-20240115",
  "rationale": "Confirmed earnings catalyst, bullish regime, top contextual rank",
  "methodology_id": "trade-signal-v1"
}
```

---

## PositionSizeRecommendation

**Published by:** position-sizing skill (deterministic or agent tier; alongside TradeSignal)  
**Use:** consume max_shares/max_notional directly — no sizing math in the execution engine

| Field | Meaning |
|---|---|
| `symbol` | ticker |
| `account_equity` | account size used for sizing calculation (Decimal string) |
| `risk_per_trade_pct` | fraction of equity to risk per trade (e.g. `"0.01"`) |
| `atr` | ATR used to calculate stop distance |
| `stop_distance` | entry_price minus stop_loss |
| `max_shares` | maximum share count (integer) |
| `max_notional` | maximum dollar allocation (Decimal string) |
| `kelly_fraction` | raw Kelly fraction before cap (informational) |

```json
{
  "symbol": "NVDA",
  "account_equity": "52340.00",
  "risk_per_trade_pct": "0.01",
  "atr": "12.40",
  "stop_distance": "5.30",
  "max_shares": 98,
  "max_notional": "2617.00",
  "kelly_fraction": "0.062",
  "methodology_id": "position-size-v1"
}
```

---

## AdvisoryAnalysis — trade explanations ("explain my day")

A `SESSION_DEBRIEF` AdvisoryAnalysis may carry `trade_explanations` — one plain-English
item per closed trade of the session (and optionally notable skipped signals):

```json
{"symbol": "<TICKER>", "action": "entered", "entry_reason": "<rule/signal, or 'reason not recorded'>",
 "exit_reason": "stopped|eod|emergency|target_hit|unknown", "pnl": "<TRADE_OUTCOME gross_pnl>",
 "tier": "approved|doubtful|unranked|null", "explanation": "<one or two plain sentences>",
 "grounded_in": ["ev_..."]}
```

The agent writes the prose; alt-agi validates it (`agent_tier/trade_explanations.py`):
an entered trade must be in the cited TRADE_OUTCOME of the run's session, `exit_reason`
must equal its `close_reason` and `pnl` its `gross_pnl` (to the cent); symbols, tickers and
numbers in the text must appear in the cited evidence; a tier must be recorded for the
symbol. The server stamps `explanation_coverage` (`complete`, `incomplete` +
`missing_symbols`, `not_assessed`). Consumers read the latest verified set with
`GET /v1/session/{date}/explanations` (read scope, account environments only).

## Consuming typed outputs

Query by `typed_output_type` to get only records with a specific schema:

```bash
curl "http://localhost:8090/v1/intelligence?strategy_id=ALT-ORB-01&environment=paper&typed_output_type=MarketRegimeAssessment&exclude_expired=true" \
  -H "Authorization: Bearer $TOKEN"
```

The `typed_output_type` parameter is indexed. Using it is significantly faster than fetching all intelligence and filtering in your application.

Export the JSON Schemas for client-side validation:

```bash
python -m alt_agi.contracts.export_schemas
# Writes contracts/v1/*.json and contracts/v1/index.json
```

---

## Next steps

- [Strategy Integration](../guides/strategy-integration.md) — build a strategy that consumes typed outputs correctly
- [Skill Development](../guides/skill-development.md) — write a custom skill that produces a new typed output type
- [Intelligence API](../reference/api/intelligence.md) — query intelligence by `typed_output_type` parameter

---

## AdvisoryAnalysis — Strategy Copilot answer (`COPILOT_ANSWER`)

A `COPILOT_ANSWER` AdvisoryAnalysis (skill `strategy-copilot`) carries only `copilot_answer`
(`CopilotAnswer`, schema `contracts/v1/copilot_answer.json`) — no observations, hypotheses,
disagreements or open questions, so it never becomes an agent finding:

```json
{"request_id": "cop_<32 hex>", "answer_text": "<plain English for a non-quant>",
 "proposals": [{"experiment_id": "<created by this run>", "parameters": {"<catalog param>": "<value>"},
                "rationale": "<why this tests the idea>"}],
 "not_possible": [{"request_fragment": "<verbatim quote of the request>",
                   "reason_code": "NOT_IN_CATALOG|OUT_OF_BOUNDS|NOT_BACKTESTABLE|FIDELITY_BLOCKED|DUPLICATE|AMBIGUOUS|OTHER",
                   "reason": "<plain reason>"}],
 "grounded_in": ["ev_..."]}
```

alt-agi validates it on write and at run verification (`agent_tier/copilot.py`): the run's
request id; proposals are runnable experiments this run created (parameters = stored
overrides), and all of them are listed; one answer per run; fragments quote the request; the
catalog read is cited; numbers are grounded. See [Strategy Copilot](strategy-copilot.md).
