---
title: Experiment Loop
description: How agent-proposed strategy experiments become deterministic backtests, pre-registered verdicts, independent replications, at most an open PR — and, once merged, forward confirmation or a proposed revert.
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
| Forward confirmation after the merge, revert proposal | alt-agi (verdict) + runner + promoter | No |
| Merge of a revert PR | A human | Yes |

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

By design, when a catalog **drops** a parameter (e.g. `dead_zone`), every QUEUED experiment
overriding it — including a queued **replication** whose primary was IMPROVED — becomes
NOT_RUNNABLE ("removed from the catalog"): the runner can no longer apply that override, so
the primary result stands but the experiment can never become PROMOTABLE; re-propose it if
the parameter returns.

## Engine fidelity — provisional verdicts

The catalog carries `"fidelity": {"status": "matched"|"partial", "gaps": [...]}`: does
the backtest engine model the live production rules? Since contract v1.6 each gap is
`{"id", "description", "affects": [parameter names] | "all"}` and every parameter carries
`fidelity_ok: bool` — true iff no unbracketed engine-vs-live gap affects it. Differences
that have an optimistic and a pessimistic resolution are **bracketed** instead (fill mode,
exit order, intra-bar ambiguity — see "Robustness corners" below) and are not gaps.

An experiment is **provisional iff a gap affects `"all"` or an overridden parameter has
`fidelity_ok: false`**; otherwise it is eligible for replication and PROMOTABLE even while
`status` is `partial` (the remaining gaps affect other parameters). Rules:

* Legacy (v1.2) gaps are plain strings: accepted, normalised to `affects: "all"` under
  `partial` (every verdict provisional, exactly as before) and to informational
  (`affects: []`) under `matched`.
* A catalog without `fidelity` is treated as `partial` with one gap affecting `"all"`
  (fail closed).
* A missing `fidelity_ok` is derived from the gaps; a `fidelity_ok: true` contradicted by a
  gap naming the parameter (or an `"all"` gap), `matched` with an `"all"` gap, or duplicate
  gap ids → 422. `fidelity_ok` is fidelity metadata: it is excluded from the catalog's params
  digest, so re-publishing a pre-v1.6 catalog version with the flags added is not a conflict.
* `GET /v1/experiments/catalog` returns `fidelity` (normalised) and `param_fidelity`
  (`{param: fidelity_ok}`).

Fidelity is stamped into `evaluation_plan.fidelity` and `evaluation_plan.param_fidelity`
(overridden parameters) at each claim. A provisional verdict is still computed and stored,
but the experiment ends `EVALUATED` with `provisional: true` and the reasons listed (the
`"all"` gap descriptions and `"<param>: fidelity_ok=false (<gap descriptions>)"`) — no
replication is queued and it can never become PROMOTABLE (also if fidelity regressed between
the primary and the replication claim). Provisional improvements are counted separately
(`provisional_improved` in the value hook) and never as value. When a gap is closed, the
same overrides form a new experiment (the dedupe identity includes whether fidelity blocks
the variant — for legacy catalogs exactly the v1.2 status, so stored identities still
dedupe) and can be re-proposed.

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
* **WORSE** iff Δ ≤ −0.02R, mean daily difference < 0, paired p < 0.05 **and** the same
  trade minimums as IMPROVED (≥ 1000 per arm full, ≥ 300 OOS; forward: the forward minimums) —
  a handful of trades never yields WORSE.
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

**Multiple testing.** Trying many variants on the same history lets some look good by luck,
so a primary IMPROVED verdict must beat a trial-corrected level: `max_p` divided by the
number of variants evaluated on the same primary window so far, this one included
(Bonferroni; `ALT_AGI_EXPERIMENT_TRIAL_CORRECTION=none` restores the plain level). The
evaluation records `trials`, `trial_correction` and `improved_max_p`. WORSE keeps `max_p`
(detecting harm never gets harder); the non-overlapping replication and the forward windows
are independent confirmations at `max_p`. The agent caps, dedupe and the human-merged
promotion PR remain.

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

**Robustness corners (v1.6).** The ambiguity rule generalises to every bracketed
engine-vs-live difference: `fill_mode` (`touch` vs `through` — a limit fills only when price
trades through it by ≥ 1 tick), `exit_order` (`stop_first` vs `target_first` when stop and
target / breakeven trigger are inside one bar) and `ambiguity_mode`. The live daily-loss
flatten is modelled exactly (no bracket). `modes` is keyed by **opaque corner names** (alt-agi
never parses them), e.g. `"amb=conservative|fill=through|exit=stop_first"`. To bound runtime
the runner posts the two extreme corners per arm (all-pessimistic, all-optimistic) plus, for
exit parameters (`profit_target_r`, `breakeven_at_r`, `eod_exit_min_before_close`), the two
`exit_order` variants with entry settings pessimistic. The catalog may declare `required_corners` (2–16 unique corner names; stamped into the plan
/ forward claim at claim time and echoed in the claim response): a result whose `modes` does
not include every required corner — or has no `modes` — is refused (422). Without it
alt-agi requires **2–16 corners**
(fewer → 422), validates each exactly like `arms`, and requires top-level `arms` to equal
`modes.conservative` when that corner exists, otherwise one of the posted corners.
IMPROVED / WORSE / NO_EFFECT only when **every** posted corner gives that verdict, otherwise
INCONCLUSIVE with first reason `ambiguity-sensitive: …` (exactly the two v1.5 modes) or
`fidelity-bracket-sensitive: <corner> <verdict>, …` (any other corner set). The label is
stored (`experiment_lifecycle.sensitivity`, `evaluation.corner_sensitivity`) and counted
(`ambiguity_sensitive` / `fidelity_bracket_sensitive`). v1.5 two-mode results behave exactly
as before.

## Lifecycle

```
QUEUED(primary) → RUNNING → NO_EFFECT | WORSE | INCONCLUSIVE → EVALUATED (terminal)
                          → any verdict while provisional (fidelity gap on an override / "all", no corners,
                            engine provenance) → EVALUATED, provisional=true (terminal)
                          → IMPROVED → QUEUED(replication) → RUNNING → IMPROVED → PROMOTABLE
                                                                     → otherwise → NOT_REPLICATED
PROMOTABLE → PR_OPENED → MONITORING (PR merged; promoted_at) | REJECTED (PR closed unmerged)
MONITORING ⇄ FORWARD claims → FORWARD_CONFIRMED (still monitored, lower cadence)
                            → REVERSAL_PROPOSED → REVERSAL_PR_OPENED → REVERTED (revert PR merged)
                                                                     → MONITORING (revert PR closed)
NOT_RUNNABLE (at creation, or catalog changed before the claim)
FAILED (3 attempts: runner-failure or 24 h claim expiry)
admin override: REJECTED from any status except RUNNING / REJECTED and the post-merge statuses
```

Runner endpoints (principal `experiment-runner`): `POST /v1/experiments/claim` (a due
FORWARD claim first, else the oldest QUEUED; 204 when empty; returns claim id, phase,
window and split dates, variant, catalog version), `POST /v1/experiments/{id}/runner-result`,
`POST /v1/experiments/{id}/runner-failure`. Results are stored as `ExperimentResult`
rows `<id>-primary` / `<id>-replication` / `<id>-forward-<window end>` (`HISTORICAL_REPLAY`)
with per-arm metrics for full / in-sample / out-of-sample and the computed `evaluation`.

Lever guard (principal `experiment-promoter`, read-only `GET /v1/analytics/levers`): the same
nightly host job reads the lever registry. For an alt-agi lever that is `active` with value
verdict `HURTS`, it opens (never merges) a PR adding the lever to alt-backend's
`ALT_AGI_LEVERS_DISABLED`. See [Analytics](../reference/api/analytics.md).

Promotion (principal `experiment-promoter`): `GET /v1/experiments/promotions` lists
PROMOTABLE / PR_OPENED experiments with the overrides, the catalog's current values, the
plan, both results and the caveats — everything the PR body needs.
`POST /v1/experiments/{id}/promotion-pr {pr_url}` records the opened PR;
`POST /v1/experiments/{id}/promotion-status {pr_url, state: merged|closed}` syncs the
outcome (merged → `MONITORING`, response `promoted: true`; experiments PROMOTED before v1.7
were moved to MONITORING by migration 16). `POST /v1/experiments/{id}/promotion
{"decision": "REJECTED", "reference"}` is the admin-only override (audited in
`admin_audit_log`); nobody can promote except through a merged PR, and nothing is rejected
after the merge (a revert goes through the forward reversal below).

`GET /v1/experiments?status=QUEUED,RUNNING` filters by lifecycle status.

## Forward confirmation (v1.7)

A merged promotion is not the end: the live paper worker now trades the new value, and
alt-agi keeps checking that the change holds up on data the backtests never saw.

* **MONITORING.** When the promotion PR syncs `merged`, alt-agi stamps `promoted_at` and
  captures `forward_state.old_values` (the catalog `current` values the experiment was
  evaluated against) and `new_values` (the overrides).
* **Forward baseline.** The forward baseline must be known: a MONITORING experiment whose
  `forward_state.old_values` does not cover every promoted parameter (e.g. its catalog version
  is gone) is never forward-claimed — the baseline is never defaulted to the current preset,
  which already holds the promoted value (baseline = variant would fake a FORWARD_CONFIRMED).
  It is flagged instead (`forward_state.baseline_unknown`, `status_reasons` "forward baseline
  unknown: …"). Migration 16 backfills `old_values` / `new_values` for experiments PROMOTED
  before v1.7 from their catalog version, exactly like a v1.7 merge.
* **FORWARD claims.** Every `EXPERIMENT_FORWARD_EVERY_DAYS` (20) NYSE trading days completed
  since the last checked forward window (or the promotion) — `EXPERIMENT_FORWARD_CONFIRMED_EVERY_DAYS`
  (60) once FORWARD_CONFIRMED — `POST /v1/experiments/claim` hands out a claim with
  `phase: "forward"` (before QUEUED work) to a runner that declares `forward` in its
  `phases`. Window = every trading day after the ET date of
  `promoted_at` up to the last completed session (cumulative), split in-sample /
  out-of-sample like the plan so the result has the usual shape; `trading_dates` lists the
  exact days. `baseline.overrides` = the old values and `variant.overrides` = the new values,
  both applied to the current base preset, with the **current** catalog / engine
  (`catalog_version` = the latest catalog; `forward.catalog_current` shows the catalog's
  current values). The runner downloads the window's bars into its own `FORWARD_DATA_DIR`
  (never `backtest_data/`), runs both arms at all corners and posts the usual runner-result
  with `phase: "forward"` and optionally `live_trades {count, mean_r, source}` (backtest-vs-live
  drift, informational). If an overridden parameter is no longer in the catalog the window is
  skipped (reason in `forward_state.last_error`).
* **Runner capability.** `POST /v1/experiments/claim` takes an optional body
  `{"phases": ["primary", "replication", "forward"]}` — the phases this runner can run
  (non-empty subset of the known phases, else 422). Absent → `["primary", "replication"]`
  (runners predating v1.7). Only claims of a listed phase are handed out, so a forward
  window is never claimed by a runner that cannot run it and no attempt is used while no
  capable runner asks; it is handed out (attempt 1) to the first runner that lists `forward`.
* **Forward verdict.** The plan's thresholds with `EXPERIMENT_FORWARD_MIN_TRADES` (200) /
  `EXPERIMENT_FORWARD_MIN_OOS_TRADES` (50) as trade-count minimums (a forward window is far
  shorter than a backtest window), the same corner rule. Before
  `EXPERIMENT_FORWARD_MIN_DAYS` (60) trading days, or when provisional (fidelity gap on a
  promoted parameter, unclean engine provenance, no corners): informational only. After it:
  **WORSE at every corner** (Δ ≤ −0.02R, mean daily difference < 0, paired p < 0.05 at each)
  → `REVERSAL_PROPOSED`; **IMPROVED, or NO_EFFECT with Δexpectancy ≥ 0 at every corner** →
  `FORWARD_CONFIRMED` (`forward_confirmed_at`; still monitored at the lower cadence, and a
  later all-corner WORSE still proposes a revert); anything else keeps the status.
  The latest verdict is on the experiment (`forward_verdict`, `forward_mode_verdicts`,
  `forward_days`, `forward_result_id`, `forward_state.history`).
* **Failures.** A forward runner-failure or an expired forward claim keeps the status; after
  `EXPERIMENT_MAX_ATTEMPTS` the window is skipped until the next cycle.
* **Reversal.** `GET /v1/experiments/reversals` (read) lists REVERSAL_PROPOSED /
  REVERSAL_PR_OPENED experiments with `revert_to` (old values), `promoted_values`, the
  promotion PR, the triggering forward result, the forward history and the PR marker
  `alt-agi-experiment-revert: <id>`. The promoter opens a revert PR (never merged by
  automation) and records it with `POST /v1/experiments/{id}/reversal-pr {pr_url}` (→
  REVERSAL_PR_OPENED; the URL must differ from every other recorded PR); `POST
  /v1/experiments/{id}/reversal-status {pr_url, state}` syncs it: merged → `REVERTED`
  (terminal, never monitored again), closed unmerged → `MONITORING` resumes.
* **Value.** `experiment_outcome_counts` reports `monitoring`, `forward_confirmed` (confirmed
  and not reverted), `reversal_proposed` and `reverted`; the value verdict adds one point per
  forward-confirmed promoted change (the strongest value evidence) and subtracts one per
  reverted change.

## Proof card

`GET /v1/experiments/{id}/proof` (read scope; same visibility rules as
`GET /v1/experiments/{id}`; also allowed for the `experiment-promoter` and `experiment-runner`
role principals) returns the experiment's **proof card** — a typed, versioned
`ExperimentProofCard` (`contracts/v1/experiment_proof_card.json`). It is read-only and
deterministic: built by `alt_agi/analytics/proof_card.py` only from stored rows (lifecycle,
evaluation plan, runner results, the catalog of the experiment's version, the proposing
agent run), with no LLM and no writes. Queries are bounded: one experiment, its primary and
replication results and the latest 10 forward results (`forward.history` lists every window).

| Section | Content |
|---|---|
| `identity` | id, lifecycle status / phase, status reasons, proposer (`created_by`, `producer_run_id`, `agent_produced` = an `agr_…` run, the run's `skill`), created / decided / promoted / forward-confirmed / reverted timestamps |
| `hypothesis` | the proposer's free text, `label: UNVERIFIED_AGENT_TEXT` (or `UNVERIFIED_PROPOSER_TEXT`), `verified: false` |
| `change` | each overridden parameter: old value (catalog `current` at `catalog_version`) → proposed value, `fidelity_ok` and the gaps that block it |
| `evidence_quality` | provisional flag + reasons, fidelity (`plan` = stamped at the latest claim, else derived from the `catalog`), `fidelity_blocking` (the v1.6 rule), engine_ref / engine_digest / baseline_digest pins, required corners |
| `plan` | the pre-registered thresholds and the primary / replication windows |
| `phases` | per result (primary, replication, forward…): combined verdict, `corners_agree`, corner sensitivity, provisional reasons, engine pins and per corner the verdict, checks and metrics (Δexpectancy R full / IS / OOS, paired t / p / days, trades and OOS trades per arm, expectancy, drawdown and Sharpe per arm and their deltas); forward results add the forward rule outcome and `live_trades` |
| `promotion` | promotion PR URL and state, reversal proposal, revert PR(s), revert marker |
| `readiness` | `{promotable, state, blockers, warnings}` (below) |
| `provenance` | `generated_at`, `content_digest`, the digest algorithm, `llm_involved: false` |

**Readiness** is computed from the card's stored fields only. `promotable` is true iff there is
no blocker: the evidence meets every promotion rule and nothing after it withdrew it.

| Blocker | When |
|---|---|
| `NOT_RUNNABLE` / `FAILED` / `REJECTED` | that lifecycle status |
| `PENDING_PRIMARY` / `MISSING_PRIMARY` | no primary result (QUEUED / RUNNING, or otherwise) |
| `PRIMARY_NOT_IMPROVED` | primary combined verdict is not IMPROVED |
| `PROVISIONAL` | a primary / replication result, or the lifecycle, is provisional |
| `FIDELITY_GAP` | a gap affects `"all"` or an overridden parameter has `fidelity_ok=false` |
| `NO_CORNERS` | a result posted no corners |
| `CORNER_DISAGREEMENT` | a result's corners disagree (combined INCONCLUSIVE) |
| `INSUFFICIENT_TRADES` | any corner fails `enough_trades` / `enough_oos_trades` |
| `ENGINE_PROVENANCE` | engine_ref not a clean 40-hex sha or engine_digest missing |
| `PENDING_REPLICATION` / `MISSING_REPLICATION` | primary IMPROVED, no replication result (queued, no window, or never recorded) |
| `NOT_REPLICATED` | replication verdict not IMPROVED (or status NOT_REPLICATED) |
| `REPLICATION_NOT_COMPARABLE` | replication engine_digest / baseline_digest differ from the primary's pins |
| `FORWARD_WORSE` / `REVERTED` | REVERSAL_PROPOSED / REVERSAL_PR_OPENED, or REVERTED |
| `STATUS_NOT_PROMOTABLE` | no other blocker but the status is not PROMOTABLE / PR_OPENED / promoted (fail closed) |

Warnings never block: `CATALOG_NOT_FOUND`, `REQUIRED_CORNERS_UNDECLARED`, `FORWARD_INFORMATIONAL`,
`FORWARD_BASELINE_UNKNOWN`, `FORWARD_NOT_RUN`.

**Digest.** `provenance.content_digest` = `sha256:` + sha256 of the canonical JSON (sorted keys,
`(",", ":")` separators, UTF-8) of the card without `provenance.generated_at` and
`provenance.content_digest`. The same stored data always gives the same digest (also sent as the
`X-Proof-Card-Digest` header), so a card can be pinned in a PR and re-verified.

**Markdown** (`?format=markdown`, `text/markdown`) renders the same card for PR bodies, which
may be public. It contains only server-computed fields (verdicts, per-corner metrics,
thresholds, windows, digests, fidelity gaps, readiness, PR / reversal state) plus a
`<!-- alt-agi-proof-card: <id> sha256:… -->` marker; status reasons, runner notes / errors and
non-runnable (unvalidated) variants are never rendered, and blockers whose detail could carry
proposer strings render a fixed explanation. The hypothesis is shown only when the proposing
agent run read no non-public evidence (`agent_tier/evidence/exposure.py::run_exposure`), fenced, labelled
unverified and `neutralise()`d (`@` mentions, `<!--`). Fail closed: no run id, an unknown run,
or a run that read account data → "Agent rationale withheld (…); full text:
GET /v1/experiments/{id}/proof (authenticated)".

MCP: `get_experiment_proof(experiment_id)` returns the JSON card (recorded in the run's
evidence ledger as `get_experiment_proof`, source reference `<id>@<content_digest>`), so Hermes
can cite a proof card instead of restating numbers.

## Honest caveats

* **BAR_MODELED**: fills are modeled from bars, not replayed from the order book.
* **SIP vs IEX**: historical bars are SIP (consolidated); the live paper worker trades
  on IEX data. Liquidity, opening prints and RVOL differ.
* **Data window**: 2016–2023 for the current runner; anything after the window is
  untested. Regimes outside it are not represented.
* **Small expectancy**: production expectancy is small, so detecting a +0.02R change
  needs thousands of trades. Many experiments will end **INCONCLUSIVE** or **NO_EFFECT**
  — that is the expected outcome, not a malfunction.
* **Fidelity**: an experiment overriding a parameter an unbracketed gap affects (or any
  experiment while a gap affects "all") is provisional and never promotable.
* **Intra-bar ambiguity**: a verdict counts only if it holds under both the conservative
  and the optimistic reading of ambiguous 1-minute bars; many otherwise-IMPROVED variants
  will end INCONCLUSIVE (ambiguity-sensitive).
* Nothing here proves a change will make money live. PROMOTABLE means "passed two
  independent pre-registered backtests", and the PR is still reviewed by a human.
  FORWARD_CONFIRMED means the change also held up in a bar-modeled backtest over the
  post-merge window — still a model, not the live fills (`live_trades` shows the drift).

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
| `ALT_AGI_EXPERIMENT_FORWARD_EVERY_DAYS` | `20` |
| `ALT_AGI_EXPERIMENT_FORWARD_CONFIRMED_EVERY_DAYS` | `60` |
| `ALT_AGI_EXPERIMENT_FORWARD_MIN_DAYS` | `60` |
| `ALT_AGI_EXPERIMENT_FORWARD_MIN_TRADES` | `200` |
| `ALT_AGI_EXPERIMENT_FORWARD_MIN_OOS_TRADES` | `50` |

Token entries the operator adds to `ALT_AGI_API_TOKENS` (dedicated identities — neither
may be an agent principal or a deterministic producer; production refuses to start on
an overlap):

```json
{"name": "experiment-runner", "token_sha256": "<sha256>", "scopes": ["write"]}
{"name": "experiment-promoter", "token_sha256": "<sha256>", "scopes": ["write"]}
```


## Regime playbooks

A **playbook** is a regime-conditional variant:
`{"overrides": {}, "playbook": {"when": "<condition>", "set": {param: value}}}`. The
runner publishes what it supports in the catalog's `playbook` block:

- `conditions`: today `spy_below_sma200` and `vix_stress`. These are the live worker's own
  pre-session regime inputs, reproduced point-in-time from daily bars.
- `params`: parameters the live worker can switch per session and that are `fidelity_ok`.
  Today these are the entry cutoff, the EOD exit and breakeven.
- `max_set`.

alt-agi validates the playbook the same way it validates overrides: condition, names,
types, bounds, and a value different from `current`. The variant digest includes the
playbook, so the same values as a global override, or under another condition, are a
different experiment.

**Measurement.** The variant arm applies the `set` values only on sessions where the
condition held. **Both arms' metric blocks** (`full`, `in_sample`, `out_of_sample` and the
`daily` series) cover those sessions only. The pre-registered thresholds (minimum trades,
minimum out-of-sample trades) therefore apply to in-regime trades. Forward confirmation
compares production without the playbook against production with it. The proof card shows
`change.regime_condition`.

**Promotion.** A passing playbook becomes an alt-backend PR that adds the condition's entry
to `RULE_MANIFEST["regime_playbooks"]`. The worker applies it at session start when its own
regime check reports that condition, and resets it the next session. A revert removes that
entry.
