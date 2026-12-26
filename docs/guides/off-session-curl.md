---
title: Off-session curl
description: What a curl session can exercise while the NYSE is closed, and what each call does.
---

# Testing alt-agi while the market is closed

The morning pipeline and the scheduled reviews wait for an NYSE session. Everything already stored, and every public lookup or pure calculation, answers on a holiday, a weekend, or after the close. This page is the set of curls that do that, and what each one returns.

These calls were run against the local container `alt-agi-alt-agi` on `127.0.0.1:8090` on 25 December 2026 (not a session). The last stored session that day was 24 December.

## What you need

| Need | Why |
|---|---|
| The service on `http://127.0.0.1:8090` | `GET /health` with no token returns `database: ready` |
| A read token | `Authorization: Bearer …`. A token whose environments include `paper`, or a token with no environment list. Write scope also satisfies a read |
| `SESSION` | The latest date from `GET /v1/session/dates`. Records for that day expire at the close, so the current list is empty and history still has them |
| Network | Market-data calls reach Yahoo, SEC EDGAR, and TickerTrace. `ALT_AGI_MARKETAUX_API_TOKEN` may be empty; news then uses the Yahoo headline feed |

```sh
export BASE=http://127.0.0.1:8090
export TOKEN=            # a read token; do not commit it
export SESSION=2026-12-24
alias agi='curl -sS -H "Authorization: Bearer $TOKEN"'
```

A closed day is behaving correctly when trading-ready is `BLOCKED` and freshness is `NOT_A_SESSION`. That is the calendar, not a failed service.

## Service, clock, and the last session

| Call | What it does |
|---|---|
| `GET /health` | Liveness. Database ready, schema version, whether the agent gateway's last probe was up. No token |
| `GET /health/trading-ready` | Would the worker have a ranking for today. On a closed day the verdict is `BLOCKED` because there is no candidates snapshot and no ranking for today |
| `GET /v1/pipeline/status` | Whether the deterministic pipeline is enabled, and whether a run is in progress. Idle on a closed day |
| `GET /v1/pipeline/runs?limit=3` | Recent pipeline runs recorded in this process |
| `GET /v1/agent/status` | Agent tier required and configured, gateway latency, active run slots, today's schedule. The schedule is empty when today is not a session |
| `GET /v1/ops/freshness` | Each expected record against its ET deadline. `NOT_A_SESSION` on a holiday |
| `GET /v1/ops/alerts` | Firing alerts and whether the monitoring heartbeat is fresh |
| `GET /v1/risk/status` | Kill switch. `trading_allowed: true` when nobody has halted |
| `GET /v1/risk/halt-events?limit=5` | History of halt and reinstate actions |
| `GET /v1/session/dates?strategy_id=ALT-ORB-01&environment=paper` | Session dates that have stored rows. Use the newest as `SESSION` |
| `GET /v1/session/today?strategy_id=ALT-ORB-01&environment=paper` | The dashboard for the ET calendar date. On a closed day it is that date with no new ranking |
| `GET /v1/session/history?session_date=$SESSION&strategy_id=ALT-ORB-01&environment=paper` | The same dashboard for a past session: regime, catalysts, ranking, readiness |
| `GET /v1/session/$SESSION/explanations?strategy_id=ALT-ORB-01` | Per-trade explanations from the verified session debrief, and whether coverage is complete |
| `GET /v1/session/events/stats` | How many server-sent-event subscribers are connected |

```sh
curl -sS $BASE/health | jq '{status,database,schema_version,agent_tier}'
agi "$BASE/health/trading-ready" | jq '{ready,verdict,session_date,checks}'
agi "$BASE/v1/pipeline/status" | jq '{enabled,running,last_check,total_runs}'
agi "$BASE/v1/pipeline/runs?limit=3"
agi "$BASE/v1/agent/status" | jq '{required,configured,gateway,active_run,schedule}'
agi "$BASE/v1/ops/freshness" | jq '{session_date,is_trading_day,overall}'
agi "$BASE/v1/ops/alerts" | jq '{heartbeat:.monitoring.status,alerts:(.alerts|length)}'
agi "$BASE/v1/risk/status"
agi "$BASE/v1/session/dates?strategy_id=ALT-ORB-01&environment=paper"
agi "$BASE/v1/session/history?session_date=$SESSION&strategy_id=ALT-ORB-01&environment=paper&include_metrics=false" \
  | jq '{session_date,readiness,skills:(.skills|keys)}'
agi "$BASE/v1/session/$SESSION/explanations?strategy_id=ALT-ORB-01" \
  | jq '{available,coverage,run_verified}'
```

## Records the worker reads

The six decision records for `SESSION` are still in history after they expire. `model_id` is `deterministic`. Regime, the premarket scan, the event calendar, and eligibility are stored under `strategy_id=__market__`. Catalysts and the ranking are stored under `ALT-ORB-01`.

| Call | What it does |
|---|---|
| `GET /v1/intelligence?typed_output_type=CandidateRanking&environment=paper&exclude_superseded=true` | The current ranking. Empty after `valid_until` (the session close) |
| `GET /v1/intelligence/history?typed_output_type=…&environment=paper&limit=1` | The latest row of that type, expiry ignored. One call per type below |
| `GET /v1/intelligence/{id}` | One record, including `typed_output`. Take the id from history |
| `GET /v1/intelligence/skill-coverage?strategy_id=ALT-ORB-01` | Which skills have published for the strategy |
| `GET /v1/intelligence/generating` | A publish that is in flight. Empty when the pipeline is idle |
| `GET /v1/intelligence/export?strategy_id=ALT-ORB-01&environment=paper&days=14&format=json` | A JSON dump of recent rows for offline reading |
| `GET /v1/snapshots?snapshot_type=CANDIDATES&environment=paper&limit=2` | Observation snapshots. Repeat for `EXECUTIONS`, `PERFORMANCE`, `DECISION`, `SIGNALS`, `TRADE_OUTCOME` |
| `GET /v1/snapshots/{id}` | One snapshot and its payload |
| `GET /v1/market-data/event-calendar?session_date=$SESSION` | The stored event calendar for that session (`published` record, `status: COMPLETE`) |
| `GET /v1/market-data/eligibility?session_date=$SESSION` | The stored eligibility assessment for that session |
| `GET /v1/analytics/timeseries?strategy_id=__market__&skill=market-regime&days=14&environment=paper` | One point per session of the regime record, for a chart |

Types to request from history: `MarketRegimeAssessment`, `PremktScanResult`, `EventCalendar`, `EligibilityAssessment`, `CatalystAssessment`, `CandidateRanking`.

```sh
for t in MarketRegimeAssessment PremktScanResult EventCalendar EligibilityAssessment CatalystAssessment CandidateRanking; do
  agi "$BASE/v1/intelligence/history?typed_output_type=$t&environment=paper&limit=1" \
    | jq --arg t "$t" '{type:$t, id:.items[0].intelligence_id, session:.items[0].session_date, model:.items[0].model_id, status:.items[0].status, strategy:.items[0].context.strategy_id}'
done
agi "$BASE/v1/snapshots?snapshot_type=CANDIDATES&environment=paper&limit=1" \
  | jq '.items[0] | {snapshot_id,snapshot_type,session_date}'
```

On 25 December the 24 December ranking was `COMPLETE`, eight names, first symbol tier `approved`. The open regime was `BULLISH` / `TRENDING` / `NORMAL`.

## Whether the gate and the experiments helped

| Call | What it does |
|---|---|
| `GET /v1/analytics/intelligence-gate?strategy_id=ALT-ORB-01&environment=paper` | Did the ranking change results versus trading without it. `COLLECTING` until the configured session and trade minimums are met |
| `GET /v1/analytics/levers?strategy_id=ALT-ORB-01&environment=paper` | The same score for each sizing or skip rule. Skip levers stay `NOT_MEASURABLE` until counterfactual replays are posted |
| `GET /v1/experiments?limit=5` | Proposed parameter tests and their server-computed verdict |
| `GET /v1/experiments/catalog` | The backtest parameter catalog the runner published |
| `GET /v1/experiments/{id}` | One experiment, its plan, and its results |
| `GET /v1/experiments/{id}/proof` | The proof card: readiness, blockers, and whether a promotion is allowed |
| `GET /v1/experiments/promotions` | Experiments waiting for a promotion pull request. Empty when none are promotable |
| `GET /v1/experiments/reversals` | Promoted experiments whose forward window says to revert. Empty when none qualify |
| `GET /v1/strategies` | Strategies on the shelf and their stage |
| `GET /v1/strategies/ALT-ORB-01?environment=paper` | The tear sheet: stage, forward record, and what evidence is still missing |

```sh
agi "$BASE/v1/analytics/intelligence-gate?strategy_id=ALT-ORB-01&environment=paper" | jq .verdict
agi "$BASE/v1/analytics/levers?strategy_id=ALT-ORB-01&environment=paper" \
  | jq '.levers[] | {lever_id, verdict:.value.verdict}'
agi "$BASE/v1/experiments?limit=5" | jq '.items[] | {experiment_id,status,verdict}'
agi "$BASE/v1/strategies/ALT-ORB-01?environment=paper" | jq .strategy
```

## Agent work already finished

| Call | What it does |
|---|---|
| `GET /v1/agent/runs?limit=20` | Recent agent runs: skill, status, session date. Does not start one |
| `GET /v1/agent/runs/{id}` | One run, including whether it verified |
| `GET /v1/agent/value?window_days=30` | Verified-run rate and the value verdict. `COLLECTING` until 28 trading days |
| `GET /v1/agent/evals?window_days=30` | Replay groups by skill, for comparing a candidate run with the real ones |
| `GET /v1/agent/findings?limit=5` | Claims extracted from advisory writes (disagreements, hypotheses, defects) |
| `GET /v1/agent/findings/{id}` | One finding and its review state |
| `GET /v1/skills` | Skill names and versions shipped in this image |
| `GET /v1/skills/session-debrief` | The text metadata for one skill |
| `GET /v1/briefing` | Decisions waiting, and deliverables for the office. Works on a closed day; the session date is today |
| `GET /v1/agent/roles/scorecard?window_days=30` | Per-role deliverables, verified rate, and tokens |
| `GET /v1/product/signals?window_days=30` | Capability gaps, tool failures, refusals, and other discovery signals |
| `GET /v1/product/proposals` | Product proposals and their status. Empty when none have been filed |

```sh
agi "$BASE/v1/agent/runs?limit=5" | jq '.items[] | {run_id,skill,status,session_date,verified}'
agi "$BASE/v1/agent/value?window_days=30" | jq '{runs:.runs.verified_rate, verdict:.verdict.verdict, reason:.verdict.reason}'
agi "$BASE/v1/briefing" | jq '{session_date,trading_day,decisions:(.decisions|length)}'
```

## Profiles, pots, and the lab

| Call | What it does |
|---|---|
| `GET /v1/profiles` | Stored profiles. A stock install has `ALT-ORB-01` only, decision right `gate` |
| `GET /v1/profiles/templates` | The persona templates and their example rules |
| `GET /v1/profiles/ALT-ORB-01` | That profile and its latest check, when one is stored |
| `GET /v1/profiles/reviews` | Advisory pots and whether their check is due. `pots: []` when nobody owns an advisory pot |
| `GET /v1/onboarding` | The notice, the interview questions, and the approach menu. Same text for every caller |
| `GET /v1/lab/knowledge` | Findings, datasets, and the cost model the lab charges |
| `GET /v1/lab/ideas` | Strategy ideas and their state |
| `GET /v1/lab/ideas/{id}` | One idea, its research, and its spec |
| `GET /v1/lab/reports/pending` | Ideas whose state has not been reported in `#lab` yet |
| `GET /v1/quarantine/log` | Snapshots that were quarantined |
| `GET /v1/db/stats` | Row counts and the database file size. A write token can read this |

```sh
agi "$BASE/v1/profiles" | jq '.profiles[] | {strategy_id,decision_right,template}'
agi "$BASE/v1/onboarding" | jq '{questions:(.questions|length), approaches:(.approaches|length)}'
agi "$BASE/v1/lab/ideas" | jq '.ideas[] | {idea_id,state,title}'
agi "$BASE/v1/db/stats" | jq .tables
```

`GET /v1/persons/me` returns 404 `no person is mapped to this principal` unless the token is an owner login. Habits, the overview, approvals, and the decision check sit behind that same person. With no advisory pot there is also no equity book, idea, or profile decision to list.

## Calculations that store nothing

`POST /v1/analytics/*` computes and returns. It does not write a row.

| Call | What it does |
|---|---|
| `POST /v1/analytics/market` | Realized vol, relative strength, breadth, and the opening gap from the arrays you send |
| `POST /v1/analytics/ranking` | A deterministic rank of the candidates you send |
| `POST /v1/analytics/performance` | Win count and realized P&L from the trades you send |
| `POST /v1/analytics/execution` | Fill ratio and slippage from the orders you send |
| `POST /v1/analytics/portfolio` | Exposure and concentration. A position's value is `notional` or `market_value`, or `price` times `qty`. A position with none of those is 422 |
| `GET /v1/risk/position-size?symbol=SPY&account_equity=50000&entry_price=700&stop_loss=690` | Share count for a 1% risk budget, capped at 10% of equity |

```sh
agi -H 'Content-Type: application/json' -d '{"spy_returns":[0.01,-0.002,0.004],"qqq_returns":[0.012,-0.001,0.003],"advance":300,"decline":200,"or_open":700,"prev_close":698}' \
  "$BASE/v1/analytics/market"
agi -H 'Content-Type: application/json' -d '{"positions":[{"symbol":"HOOD","price":"50","qty":"20"}],"equity":"5000","sectors":{"HOOD":"Financials"}}' \
  "$BASE/v1/analytics/portfolio"
agi "$BASE/v1/risk/position-size?symbol=SPY&account_equity=50000&entry_price=700&stop_loss=690"
```

## Public market data

These do not read the session store. They fetch or serve a short-lived cache. On a holiday the bars and the calendar are the last sessions' data.

| Call | What it does |
|---|---|
| `GET /v1/market-data/daily?symbol=SPY` | Recent daily bars |
| `GET /v1/market-data/regime-inputs?days=10&before=$SESSION` | SPY, QQQ, and VIX figures the regime skill uses, as of the prior close |
| `GET /v1/market-data/news?symbols=AAPL&max_articles=2&provider=yahoo` | Headlines. `provider=yahoo` avoids Marketaux when that token is unset |
| `GET /v1/market-data/earnings-calendar?symbols=AAPL` | The next earnings date and estimates |
| `GET /v1/market-data/economic-calendar?start=2026-12-22&end=2026-12-31` | Scheduled macro releases in the window |
| `GET /v1/market-data/sec-filings?symbol=AAPL&forms=8-K` | Recent filings for one symbol |
| `GET /v1/market-data/intraday?symbol=SPY&interval=60m&days=1` | Intraday bars. The holiday itself has none; the call still returns the latest available day |
| `GET /v1/market-data/sector-uptrend` | How many sector ETFs are in an uptrend, and the verdict |
| `GET /v1/market-data/etf-flow?symbol=AAPL&limit=3` | Institutional ETF holding changes for one symbol |
| `GET /v1/market-data/gap-scanner?limit=3&phase=regular` | Names gapping with relative volume, from the screener |
| `GET /v1/market-data/catalyst-vetoes?symbols=HOOD&session_date=$SESSION` | Whether a new filing would veto a long. `session_date` must be today or the previous trading day |

```sh
agi "$BASE/v1/market-data/daily?symbol=SPY" | jq '.symbols.SPY | {available,bar_count,dates}'
agi "$BASE/v1/market-data/sector-uptrend" | jq '{verdict,uptrend_pct}'
agi "$BASE/v1/market-data/catalyst-vetoes?symbols=HOOD&session_date=$SESSION" | jq '{session_date,symbols:(.symbols // .results)}'
```

## Calls a read token cannot make

The route exists. The refusal is the principal, and it is the same on a closed day.

| Call | Who can call it | What it does |
|---|---|---|
| `GET /v1/agent/findings/escalations` | `issue-filer` or admin | Defects eligible to become a GitHub issue |
| `GET /v1/lab/specs` | `experiment-runner` | Strategy specs waiting to be built |
| `GET /v1/db/backups` | admin | Backup files on disk |
| `GET /v1/audit/admin` | admin | The admin audit log |
| `POST /v1/pipeline/trigger` | admin | Asks the pipeline to rank today's candidates. On a closed day the poll exits immediately, so a successful call still does not publish a new ranking |
| `GET /v1/persons/me` | an owner login | The person mapped to the token, and their pots |

## Leave these for a session, or do not curl them here

They change the live system or start a model.

- `POST /v1/agent/runs` starts a skill on the gateway.
- `POST /v1/copilot/requests` starts a copilot run. On a trading day it is also refused between 16:00 and 17:30 ET.
- `POST /v1/risk/halt` and `POST /v1/risk/reinstate` flip the kill switch.
- `POST /v1/import/backend`, `POST /v1/db/purge`, `POST /v1/db/checkpoint`, and `POST /v1/db/backup`.
- `POST /v1/experiments`, runner claims, and promotion updates.
- `POST /v1/profiles/{id}/check` writes a profile check. `dry_run=true` does not store one, and it requires admin.
- `PUT` and `POST` under `/v1/persons` and `/v1/lab` write pots, ideas, or research.

Saving a lab idea does not start research on a closed day. The run-now bridge waits for the next NYSE session. Reading the idea does not.
