# Code quality: gates and end-state scorecard

This page records the quality standard (refactoring plan, Part 1), what CI enforces, and how
far the code is from the targets after Phase 8. Every number was measured on the tree that
introduced this page. To reproduce a number, run the command named in its row.

## What CI enforces

`scripts/quality_gate.py` runs in the `quality-ratchet` job. Most gates are ratchets: they
fail when a metric gets worse than its baseline in `quality/*.json`. When a change improves
a metric, regenerate the baselines in the same PR with
`uv run python scripts/quality_gate.py --update`. The baseline diff is then part of the review.

| Gate | Rule | Kind |
|---|---|---|
| `ruff` | Expanded rule set (`quality/ruff-expanded.toml`): no rule's count may rise | ratchet |
| `format` | `ruff format --check`: 0 files to reformat | hard (baseline 0) |
| `complexity` | No new function with CC ≥ 15. No new file with MI < 20. Listed offenders may not get worse. The xenon average grade may not drop | ratchet + hard cap for new code |
| `mypy` | 0 errors | hard (baseline 0) |
| `size` | No new file over 600 SLOC. No new function over 80 lines (`def` line through last line). No `global` statement anywhere. Listed offenders may not grow | hard cap for new code |
| `imports` | Every import-linter contract in `.importlinter` passes. **Any `ignore_imports` fails the gate.** | hard |

Other locks:

- **Coverage.** The `fail_under` floor in `pyproject.toml` is 89.
- **Docs.** `tests/contract/test_docs_generated.py` fails in these cases:
  - AGENTS.md's generated sections are out of date. Regenerate them with
    `uv run python scripts/gen_docs.py`. The generated sections cover endpoints, config,
    roles, migrations, MCP tools, skills/schedule and alerts.
  - A setting is missing from `docs/reference/configuration.md`.
  - A doc states a test count.
- **Goldens.** `tests/golden` pins the worker-facing interfaces and the pipeline outputs.

## Scorecard against Part 1

Status: **met** means the target is reached. **cap** means new code is held to the hard
limit and the listed residuals are frozen. **open** means the target is not reached.

| # | Standard (target / hard limit) | Start (Part 2) | Now | Status |
|---|---|---|---|---|
| S1 | File size ≤ 400 SLOC (600) | 18 files > 500 lines, 7 > 1,000, max 2,524 | 14 files > 400 SLOC, **4 > 600** (max 900) | cap |
| S2 | Function size ≤ 40 lines (80) | 120 > 50, 27 > 100, max 500 | 132 > 40, **30 > 80** (max 360) | cap |
| S3 | CC ≤ 10 (15); MI ≥ 20 | 113 functions CC ≥ 15 (max 95); 12 files MI < 20 | 122 CC > 10, **33 CC ≥ 15** (31 > 15, max 50); **1 file MI < 20**; average grade A (3.8) | cap |
| S4 | Parameters ≤ 5 (7) | 39 functions > 7 | 63 > 5, **30 > 7** (PLR0913) | open (ratchet) |
| S5 | Layering, no cycles | 3 cycles (largest 23 modules); 278 function-local imports | 13 contracts, **0 ignores** (enforced). 3 cycles remain through function-local imports (sizes 2, 9, 19) | partly met |
| S6 | SQL only in storage | 50 `execute` calls outside storage | **0** | met |
| S7 | mypy 0 errors | 222 | **0** | met |
| S8 | Errors mapped once | 199 broad `except Exception` | 119 BLE001, 248 TRY003 | open (ratchet) |
| S9 | No module-level runtime state | 20 `global` statements | **0** (enforced) | met |
| S10 | Grouped settings, one role map | 123 flat settings | grouped `config/` package, one role registry | met |
| S11 | Coverage ≥ 90 %, no flaky tests | 87 %, 1 flaky | **92 %** (statement), random order, 3 seeds green | met (overall) |
| S12 | ~0 expanded-lint violations | 3,033 | **922** | open (ratchet) |
| S13 | Frozen migrations | migrations imported feature code | one frozen module per migration | met |
| S14 | Generated docs | 7 of 10 spot checks stale | generated + CI check | met |

Commands for the numbers above:

- S1/S2/S9: `uv run python scripts/quality_gate.py size`
- S3: `radon cc -j alt_agi` and `radon mi -j alt_agi`
- S4/S8/S12: `ruff check --config quality/ruff-expanded.toml alt_agi --statistics`
- S5: `uv run lint-imports`, plus a Tarjan SCC over the grimp graph
- S11: `pytest --cov=alt_agi`

## Residual violations, and why they remain

Every item below is frozen by the gates: it cannot grow, and new code cannot add to the
list. Most residuals sit on the order path or in parsers of third-party formats. Splitting
them is a behaviour-sensitive refactor that needs its own PR, with the goldens and a
shadow comparison as proof. It should not be folded into a lock-in PR.

### Files over 600 SLOC (S1)

- `storage/experiment_loop.py` (900): the experiment lifecycle repository. Split per
  lifecycle phase (create / claim / result / forward / promotion).
- `pipeline/runner.py` (824): the premarket and CANDIDATES chain. Its big functions are
  listed below and are the first refactor target. Golden-pinned.
- `contracts/core.py` (784): Pydantic models and enums. Large but flat, with no logic
  worth splitting. Splitting it would churn every import and the JSON-schema exports.
- `adapters/yahoo_finance.py` (652): three `_fetch_*_sync` parsers, one per endpoint
  shape. Split into one module per endpoint.

### Functions over 80 lines (S2), 30 in total

- `pipeline/runner.py::_run_pipeline_for_snapshot` (360) and
  `::_run_premarket_scan_if_needed` (93): the order-path chain. Golden-pinned.
- `pipeline/event_risk.py::build_event_calendar` (157) and `::build_eligibility` (153):
  multi-provider assembly. Golden-pinned.
- `storage/experiment_loop.py`: `create`, `record_result` and `record_forward_result`,
  plus their `_do` transaction bodies. `storage/ops_alerts.py::upsert` (+ `_do`). These are
  single DuckDB transactions; splitting them needs care with the single-writer executor.
- `storage/repos/purge.py`: three purge categories (81–105 lines).
- `storage/migrate_sqlite.py::migrate` (218): one-way legacy migration tool. Frozen code,
  so do not refactor it.
- `api/session.py`: `session_today`, `session_stream` and `session_history`, which
  assemble the dashboard payloads.
- Adapters: `tradingview_screener._run_scan_sync` and the three `yahoo_finance._fetch_*`
  functions.
- `analytics/market.py`: `follow_through_day` and `distribution_day_count`.
  `analytics/performance.py::garch_vol_forecast`. These are numeric routines with golden
  values.
- `extractors/`: `build_report`, `Extractor.run`, `annotate_catalysts` (shadow features).
- `ops/freshness.py::evaluate`.

### CC ≥ 15 (S3), 33 functions

The worst are `build_event_calendar` (50), `extractors/evaluation.build_report` (47),
`migrate_sqlite.migrate` (45), `build_eligibility` (40),
`contracts/experiments.CatalogParam._current_is_valid` (37), `ops/freshness.evaluate` (36),
and the two scraper parsers (33). `quality/complexity_baseline.json` has the full list.
Phase 8 removed every CC ≥ 15 function from `adapters/agent_harness.py` and `main.py`.

### MI < 20 (S3)

`contracts/experiments.py` (16.0) is the catalog-parameter validator, which has one branch
per parameter type. It should become a small validator table per type.

### Parameters, broad excepts, expanded lint (S4, S8, S12)

The expanded set has 922 violations. The largest groups:

- TRY003 (248): long messages in `raise`.
- BLE001 (119): `except Exception`. Almost all of these are at IO or loop boundaries and
  are logged.
- PLR2004 (105): magic numbers.
- PLR0913/PLR0917 (63/32): too many arguments. The MCP tools and FastAPI endpoints mirror
  their wire parameters.
- RUF001/RUF002 (86): `—` and `×` in strings and docstrings.
- UP042 (27): `str, Enum` → `StrEnum`. This changes `format()` output, so it needs a
  golden check before it can be done.

These rules are ratcheted, not blocking. Phase 8 fixed B905 and SIM105 mechanically
(-58 violations).

### Import cycles (S5)

Three strongly connected components remain. Each runs through function-local imports,
which import-linter's direct-import contracts do not model as layering violations:

- `storage.duckdb_database` ↔ `storage.ops_store`: the ops schema is created at connect.
- `observability` ↔ `pipeline` / `adapters`: the state collector reads pipeline state,
  and the adapters count provider metrics. The fix is to have the pipeline push its state
  to `observability` instead.
- `agent_tier.service` ↔ its sibling modules: `service` is the facade, and the siblings
  call back into it.

The contracts have no exceptions left. These cycles are the remaining S5 work.

## Changing the baselines

- **A metric improved.** Run `--update` and commit the `quality/*.json` diff together with
  the change.
- **A metric got worse.** Fix the code. Do not edit a baseline upward. Do not add
  `ignore_imports` to `.importlinter`: the gate refuses it.
