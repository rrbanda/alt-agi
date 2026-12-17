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
| Verdict (paired-by-day t-test + guards) | alt-agi `analytics/experiment_eval.py` | No |
| Schedule the replication | alt-agi | No |
| PR content, parameter → file mapping, opening the PR | alt-backend promoter | No |
| Merge | A human | Yes |

## Parameter catalog

The runner publishes what it can backtest: `PUT /v1/experiments/catalog` (principal
`experiment-runner` only). Each parameter has a `type` (`float`, `int`, `bool`, `enum`,
`time_range|null`), its `current` production value, bounds or choices (`time_range|null`
must publish `min`, `max` — HH:MM — and `max_minutes`; a variant outside them is
NOT_RUNNABLE at creation, so it never burns runner attempts); the catalog also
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
`duplicate: true`) unless that experiment ended FAILED or NOT_RUNNABLE (no verdict — it may
be re-proposed). Identity = base preset + normalized sorted
overrides + the baseline (every parameter's current value) + the overridden parameters'
type/bounds/choices + data window + engine fidelity status. It deliberately ignores the
runner's `catalog_version` alone, which also changes with wording — a reworded catalog
must not let the agent repeat a variant. For agent principals additionally: at most
`EXPERIMENT_MAX_QUEUED` (3) experiments may be QUEUED/RUNNING (`409
EXPERIMENT_QUEUE_FULL`); at most `EXPERIMENT_MAX_PER_RUN` (1) runnable proposal per agent
run (`409 EXPERIMENT_RUN_LIMIT`).

The research slot may end with `report_no_op` only if its own evidence ledger (entries
minted by the MCP tools, not writable by the agent) shows a full queue or no catalog, or a
**duplicate** variant — the weak case. A duplicate-justified no-op additionally needs the
same run to have read `get_experiment_catalog` (published catalog), `list_experiments` and
a recent `session-debrief` / `pipeline-audit` record, and is capped at
`EXPERIMENT_MAX_DUPLICATE_NO_OPS` (2) per `EXPERIMENT_DUPLICATE_NO_OP_WINDOW_DAYS` (7).
The justification is stored in `agent_runs.outcome_detail.justification`, and
`experiment_outcome_counts` reports `duplicate_no_ops` separately as low-quality no-ops.
Residual: the server cannot prove no runnable non-duplicate variant existed — the reads
prove the agent looked, the cap and the separate count keep the path from becoming the
default; within the cap an agent can still use it lazily.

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
  Δexpectancy (per trade) ≥ +0.02R on the full window; mean **daily** difference > 0 on
  the full window, in-sample **and** OOS; paired-by-day two-sided p < 0.05 on the full
  window; variant max drawdown not worse than baseline by more than 2 percentage points;
  variant Sharpe ≥ baseline Sharpe − 0.05.
* **WORSE** iff Δ ≤ −0.02R, mean daily difference < 0 and paired p < 0.05.
* **NO_EFFECT** iff |Δ| < 0.02R with enough trades.
* **INCONCLUSIVE** otherwise (too few trades, sign disagreement, not significant,
  drawdown or Sharpe guard failed).

**Significance test (contract v1.3).** The runner posts, per arm and segment, `daily`:
`[{"date", "sum_r", "n"}]` covering every NYSE trading day of the segment (zero-trade days
with `sum_r 0, n 0`; the claim response lists the exact `trading_dates`). alt-agi rejects
(422) series whose dates differ across arms or from the plan window, whose `n` do not add
up to `n_trades`, or whose `sum_r` do not add up to `mean_r × n_trades` (1e-6 relative),
and where `full` ≠ in-sample + OOS. The verdict's p-value is a paired t-test on per-day
`variant.sum_r − baseline.sum_r` over the full window (df = days − 1); the Student-t tail
is a regularized incomplete beta (no scipy). Per-trade Welch is still reported
(`evaluation.welch`) for information only. Why: trades within a day are correlated (same
open, same regime), so per-trade Welch overstates the effective sample size and can
overstate significance — it is not a conservative bound, even though the overlap between
arms works the other way. Residual assumptions: daily differences are treated as
independent across days (no serial-correlation correction) and roughly normal. The paired
test measures per-day total R, the effect size is per-trade expectancy; both must agree for
IMPROVED (a variant that trades less but better can be INCONCLUSIVE). Only a digest of the
daily series (`daily_digest`) is stored on the result.

**Multiple testing.** Each experiment is tested at `max_p` with no family-wise / FDR
correction. False discoveries across many proposals are mitigated, not controlled: the
mandatory non-overlapping replication (an independent second test), the agent caps (1
runnable proposal per run, 3 in flight) and dedupe bound the number of tests, and a human
merges every promotion PR.

**Engine provenance and pinning (v1.4).** `engine_ref` (git sha) is provenance only: it must
be a clean 40-hex sha, else the verdict is provisional ("engine_ref not clean"), but it is no
longer compared across phases — origin/main moves almost daily. The runner also posts
`engine_digest`: a sha256 (64 hex) over every source file that can affect backtest results
(the engine's backtest/ modules and the app/ modules they import, sorted by repo path, plus
`uv.lock` and the data cache manifest digest). A missing or non-64-hex `engine_digest` is
stored but provisional ("engine_digest missing"). The runner posts `baseline_digest` (sha256
of the baseline's effective params); alt-agi pins `primary_engine_digest` and
`baseline_digest` (and `primary_engine_ref`, for provenance) in the evaluation plan when the
primary result is recorded (the replication claim echoes them under `pinned`). A replication
must report the same `engine_digest` and `baseline_digest`, else NOT_REPLICATED (result
provisional, reasons "engine changed" / "baseline changed"); a different `engine_ref` with the
same digest replicates normally. A
catalog re-stamp that changes any non-overridden `current` while a replication is queued →
NOT_RUNNABLE ("baseline changed"). Results for an expired claim are refused (409); expired
claims are swept on every claim, runner-failure and agent poll tick.

**Intra-bar ambiguity robustness (v1.5).** 1-minute bars often cannot tell whether price
crossed the opening-range level inside a bar (~70% of crossings were ambiguous on a 2022
sample; reading them conservatively vs optimistically moved a 20-day run from +0.021R to
−0.004R). A verdict must therefore hold under both readings. An engine with
`ambiguity_mode` runs every arm twice and posts
`modes: {"conservative": {baseline, variant}, "optimistic": {baseline, variant}}` — each
mode has exactly the shape of `arms` (per-arm full / in-sample / OOS metrics with `daily`)
and is validated exactly like it (sums, partition, both arms, the same trading days, the
plan window's coverage; any failure → 422). Top-level `arms` must equal
`modes.conservative` (back-compat). alt-agi computes the verdict for each mode with the
same functions and combines them: **IMPROVED / WORSE / NO_EFFECT only when both modes give
that verdict, otherwise INCONCLUSIVE** (first reason `ambiguity-sensitive: conservative X,
optimistic Y`). Replication applies the same rule, so a replication whose modes disagree is
NOT_REPLICATED. A result **without `modes`** (engine without `ambiguity_mode`) is stored
but provisional (`ambiguity robustness unavailable`): never replicated, never PROMOTABLE.
Per-mode verdicts are stored on the experiment (`mode_verdicts`,
`replication_mode_verdicts` — `GET /v1/experiments`, MCP `list_experiments` /
`get_experiment`) and on the result (`mode_verdicts`, `mode_evaluations`, `mode_arms`
without the daily series, `mode_daily_digests`); `evaluation.verdict` is the combined one.
The value hook counts `improved` / `promotable` only for robust, non-provisional verdicts
and reports `ambiguity_sensitive` (primary INCONCLUSIVE because the modes disagreed)
separately. Runner runtime roughly doubles; its baseline cache key includes the mode.

## Lifecycle

```
QUEUED(primary) → RUNNING → NO_EFFECT | WORSE | INCONCLUSIVE → EVALUATED (terminal)
                          → any verdict under partial fidelity / without modes → EVALUATED, provisional=true (terminal)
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
* **Intra-bar ambiguity**: a verdict counts only if it holds under both the conservative
  and the optimistic reading of ambiguous 1-minute bars; many otherwise-IMPROVED variants
  will end INCONCLUSIVE (ambiguity-sensitive).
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
| `ALT_AGI_EXPERIMENT_MAX_DUPLICATE_NO_OPS` | `2` |
| `ALT_AGI_EXPERIMENT_DUPLICATE_NO_OP_WINDOW_DAYS` | `7` |

Token entries the operator adds to `ALT_AGI_API_TOKENS` (dedicated identities — neither
may be an agent principal or a deterministic producer; production refuses to start on
an overlap):

```json
{"name": "experiment-runner", "token_sha256": "<sha256>", "scopes": ["write"]}
{"name": "experiment-promoter", "token_sha256": "<sha256>", "scopes": ["write"]}
```
