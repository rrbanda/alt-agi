---
title: Experiment Loop
description: How agent-proposed strategy experiments become deterministic backtests, pre-registered verdicts, independent replications and — at most — an open PR.
---

# Experiment loop

The agent tier proposes; deterministic code decides. A strategy change suggested by the
agent is never applied to the trading worker. It becomes a **variant** (1–3 parameter
overrides), is backtested by the alt-backend runner against the production baseline,
evaluated by alt-agi against thresholds fixed **before** the backtest ran, replicated on
an independent window, and — only if both windows pass — turned into an alt-backend
**pull request** that a human merges.

| Step | Who | Judgment? |
|---|---|---|
| Choose what to test, write the hypothesis | Hermes (`strategy-optimization` at 16:40 ET, or on demand) | Yes — the only LLM step |
| Validate the variant, stamp the evaluation plan, dedupe, cap the queue | alt-agi | No (deterministic) |
| Backtest baseline and variant, compute per-arm metrics | alt-backend runner | No |
| Verdict (Welch test + guards) | alt-agi `analytics/experiment_eval.py` | No |
| Schedule the replication | alt-agi | No |
| PR content, parameter → file mapping, opening the PR | alt-backend promoter | No |
| Merge | A human | Yes |

## Parameter catalog

The runner publishes what it can backtest: `PUT /v1/experiments/catalog` (principal
`experiment-runner` only). Each parameter has a `type` (`float`, `int`, `bool`, `enum`,
`time_range|null`), its `current` production value, bounds or choices; the catalog also
lists the `data_window` and what is `not_backtestable` (sector caps, alt-agi regime
factors, eligibility exclusions, event-calendar rules, …). `catalog_version` is the
runner's hash of the params: the same version with different params is refused (409);
re-publishing is idempotent. `GET /v1/experiments/catalog` and the MCP tool
`get_experiment_catalog` return the latest catalog, its engine `fidelity` and the queue
state.

**Catalog changes and queued work.** The runner's `catalog_version` hashes the whole
catalog, wording included. When it changes, a QUEUED experiment becomes NOT_RUNNABLE
only if a parameter it overrides disappeared or changed its type, bounds or choices, if
the new `current` equals the override (the variant would be the baseline), or if its
stamped windows fall outside the new data window. Otherwise it is re-stamped with the new
version (on publish and again at claim). Description, `not_backtestable` and fidelity
changes never invalidate queued work.

## Engine fidelity — provisional verdicts

The catalog carries `"fidelity": {"status": "matched"|"partial", "gaps": [...]}`: does
the backtest engine model the live production rules? Today it does not (`partial`):
every entry is modelled as a stop at the opening-range boundary while live uses a
confirm-limit with a 600 s retest at `entry_limit` and no chasing; `rs_filter` /
`range_filter` are applied live but not in the engine; the dead zone is applied in the
backtest but not live; the macro blackout and the SPY<SMA200 haircut never trigger over
2016–2023. A catalog without `fidelity` is treated as `partial` (fail closed).

Fidelity is stamped into `evaluation_plan.fidelity` at each claim. If it is `partial`
the verdict is still computed and stored, but the experiment ends `EVALUATED` with
`provisional: true` and the gaps listed — no replication is queued and it can never
become PROMOTABLE. **An experiment can only reach PROMOTABLE once the engine models the
live entry rules.** Provisional improvements are counted separately
(`provisional_improved` in the value hook) and never as value. Once the engine matches,
the same overrides form a new experiment (the dedupe identity includes the fidelity
status) and can be re-proposed.

## Proposal and validation

`POST /v1/experiments` (MCP `create_experiment`) may carry
`variant = {base_preset, catalog_version?, overrides}`. alt-agi checks every override
against the **current** catalog — name exists, type, bounds, enum choices,
`["HH:MM","HH:MM"]` or null for time ranges, 1–3 overrides, none equal to `current`,
`catalog_version` omitted (stamped) or current.

* Valid → `QUEUED`, with a server-stamped, immutable `evaluation_plan`.
* Free text, invalid, or no catalog yet → `NOT_RUNNABLE` with `status_reasons` (stored,
  never run).
* Clients cannot send `status`, `evaluation_plan`, verdicts or PR fields (422).

Server-side guards: an **identical experiment** returns the existing one (`200`,
`duplicate: true`) whatever its status. Identity = base preset + normalized sorted
overrides + the baseline (every parameter's current value) + the overridden parameters'
type/bounds/choices + data window + engine fidelity status. It deliberately ignores the
runner's `catalog_version` alone, which also changes with wording — a reworded catalog
must not let the agent repeat a variant. For agent principals additionally: at most
`EXPERIMENT_MAX_QUEUED` (3) experiments may be QUEUED/RUNNING (`409
EXPERIMENT_QUEUE_FULL`); at most `EXPERIMENT_MAX_PER_RUN` (1) runnable proposal per agent
run (`409 EXPERIMENT_RUN_LIMIT`).

The research slot may end with `report_no_op` only if its own evidence ledger (entries
minted by the MCP tools, not writable by the agent) shows a full queue, no catalog, or a
duplicate variant after a `list_experiments` read.

## Pre-registered evaluation plan

Stamped at creation from configuration; later configuration changes never alter it.

* **Primary window**: the last `EXPERIMENT_WINDOW_YEARS` (3) years of the catalog data
  window. A full 2016–2023 production run takes ~11 h per arm on the runner host; three
  years take ~4–5 h and give roughly 10k trades per arm.
* **Replication window**: the earliest N years of the data window, truncated so it ends
  before the primary window starts (no overlap). Fewer than
  `EXPERIMENT_MIN_REPLICATION_DAYS` (250) trading days → no replication window; such an
  experiment can never become PROMOTABLE.
* Each window is split chronologically by NYSE trading days: first 70% in-sample, last
  30% out-of-sample.
* Primary metric: mean R per trade (`expectancy_r`), variant minus baseline.

**Verdict** (per window, from the runner's per-arm metrics; a runner verdict is never
accepted):

* Fidelity: if the engine fidelity at claim time is `partial`, any verdict below is
  provisional (see above).
* **IMPROVED** iff all: ≥ 1000 trades per arm (full window) and ≥ 300 per arm OOS;
  Δexpectancy ≥ +0.02R on the full window **and** > 0 in-sample **and** > 0 OOS; Welch
  two-sided p < 0.05 on the full window; variant max drawdown not worse than baseline by
  more than 2 percentage points; variant Sharpe ≥ baseline Sharpe − 0.05.
* **WORSE** iff Δ ≤ −0.02R with p < 0.05.
* **NO_EFFECT** iff |Δ| < 0.02R with enough trades.
* **INCONCLUSIVE** otherwise (too few trades, sign disagreement, not significant,
  drawdown or Sharpe guard failed).

Welch's test is computed from summary statistics (`expectancy_r`, `std_r` with ddof=1,
`n_trades`) with the Student-t tail implemented as a regularized incomplete beta (no
scipy). Baseline and variant trade mostly the same days and names, so their R values are
positively correlated and the independent-samples test is conservative.

## Lifecycle

```
QUEUED(primary) → RUNNING → NO_EFFECT | WORSE | INCONCLUSIVE → EVALUATED (terminal)
                          → any verdict under partial fidelity → EVALUATED, provisional=true (terminal)
                          → IMPROVED → QUEUED(replication) → RUNNING → IMPROVED → PROMOTABLE
                                                                     → otherwise → NOT_REPLICATED
PROMOTABLE → PR_OPENED → PROMOTED (PR merged) | REJECTED (PR closed unmerged)
NOT_RUNNABLE (at creation, or catalog changed before the claim)
FAILED (3 attempts: runner-failure or 24 h claim expiry)
admin override: REJECTED from any status except RUNNING / PROMOTED / REJECTED
```

Runner endpoints (principal `experiment-runner`): `POST /v1/experiments/claim` (oldest
QUEUED first; 204 when empty; returns claim id, phase, window and split dates, variant,
catalog version), `POST /v1/experiments/{id}/runner-result`,
`POST /v1/experiments/{id}/runner-failure`. Results are stored as `ExperimentResult`
rows `<id>-primary` / `<id>-replication` (`HISTORICAL_REPLAY`) with per-arm metrics for
full / in-sample / out-of-sample and the computed `evaluation`.

Promotion (principal `experiment-promoter`): `GET /v1/experiments/promotions` lists
PROMOTABLE / PR_OPENED experiments with the overrides, the catalog's current values, the
plan, both results and the caveats — everything the PR body needs.
`POST /v1/experiments/{id}/promotion-pr {pr_url}` records the opened PR;
`POST /v1/experiments/{id}/promotion-status {pr_url, state: merged|closed}` syncs the
outcome. `POST /v1/experiments/{id}/promotion {"decision": "REJECTED", "reference"}` is
the admin-only override (audited in `admin_audit_log`); nobody can mark an experiment
PROMOTED except through a merged PR.

`GET /v1/experiments?status=QUEUED,RUNNING` filters by lifecycle status.

## Honest caveats

* **BAR_MODELED**: fills are modeled from bars, not replayed from the order book.
* **SIP vs IEX**: historical bars are SIP (consolidated); the live paper worker trades
  on IEX data. Liquidity, opening prints and RVOL differ.
* **Data window**: 2016–2023 for the current runner; anything after the window is
  untested. Regimes outside it are not represented.
* **Small expectancy**: production expectancy is small, so detecting a +0.02R change
  needs thousands of trades. Many experiments will end **INCONCLUSIVE** or **NO_EFFECT**
  — that is the expected outcome, not a malfunction.
* **Fidelity**: until the engine models the live entry rules, every verdict is
  provisional and nothing is promotable.
* Nothing here proves a change will make money live. PROMOTABLE means "passed two
  independent pre-registered backtests", and the PR is still reviewed by a human.

## Configuration

| Variable | Default |
|---|---|
| `ALT_AGI_EXPERIMENT_RUNNER_PRINCIPALS` | `experiment-runner` |
| `ALT_AGI_EXPERIMENT_PROMOTER_PRINCIPALS` | `experiment-promoter` |
| `ALT_AGI_EXPERIMENT_WINDOW_YEARS` | `3` |
| `ALT_AGI_EXPERIMENT_SPLIT_FRACTION` | `0.7` |
| `ALT_AGI_EXPERIMENT_MIN_REPLICATION_DAYS` | `250` |
| `ALT_AGI_EXPERIMENT_MIN_TRADES` | `1000` |
| `ALT_AGI_EXPERIMENT_MIN_OOS_TRADES` | `300` |
| `ALT_AGI_EXPERIMENT_MIN_DELTA_R` | `0.02` |
| `ALT_AGI_EXPERIMENT_MAX_P` | `0.05` |
| `ALT_AGI_EXPERIMENT_MAX_DD_WORSENING` | `0.02` |
| `ALT_AGI_EXPERIMENT_SHARPE_TOLERANCE` | `0.05` |
| `ALT_AGI_EXPERIMENT_CLAIM_TTL_HOURS` | `24` |
| `ALT_AGI_EXPERIMENT_MAX_ATTEMPTS` | `3` |
| `ALT_AGI_EXPERIMENT_MAX_QUEUED` | `3` |
| `ALT_AGI_EXPERIMENT_MAX_PER_RUN` | `1` |

Token entries the operator adds to `ALT_AGI_API_TOKENS` (dedicated identities — neither
may be an agent principal or a deterministic producer; production refuses to start on
an overlap):

```json
{"name": "experiment-runner", "token_sha256": "<sha256>", "scopes": ["write"]}
{"name": "experiment-promoter", "token_sha256": "<sha256>", "scopes": ["write"]}
```
