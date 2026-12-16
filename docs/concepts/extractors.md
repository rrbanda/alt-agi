---
title: Extractors
description: Schema-constrained LLM classification of point-in-time text, with provenance, evaluation and a promotion policy.
---

# Extractors

An **extractor** is an LLM (or decision model) that labels point-in-time text, such as
8-K items and news headlines, with a fixed output schema. Its output is a **feature**.
It is never a trade decision. Extractors run pre-market inside catalyst research,
their results are cached, and every output is stored with full provenance.

Why the role is this narrow:

- LLMs add value in trading mainly as classifiers of text, used as features. When they
  act as agents they mostly earn beta, not alpha.
- Outputs are not deterministic, even at temperature 0, and they change between model
  versions.
- Fabricated or injected news fools LLM classifiers most of the time. Text from the
  internet is adversarial input.

That is why LLMs stay off the order path. The ORB worker treats catalyst and ranking
output as log-only.

## What runs

| Task | Version | Output |
|---|---|---|
| `catalyst_classification` | 1.0.0 | `label` (the deterministic taxonomy, including `OFFERING` and `BEARISH_NEWS`), `direction`, `confidence`, `is_material`, `evidence_ids` |
| `dilution_detection` | 1.0.0 | `is_dilutive`, `instrument` (public offering / ATM / registered direct / private placement / convertible / shelf), `confidence`, `evidence_ids` |

`GET /v1/extractors/tasks` lists each task's `prompt_sha256`. That hash covers the
system prompt, the templates and the output JSON schema, so any edit produces a new hash.

When `ALT_AGI_EXTRACTOR_ENABLED=true`, `run_catalyst_research` adds these **shadow**
fields to each catalyst item:

```
llm_label, llm_direction, llm_confidence, llm_is_material, llm_evidence_refs, llm_flags,
extractor_run_id, llm_dilutive, llm_dilution_instrument, llm_dilution_confidence,
dilution_extractor_run_id
```

The extractor never touches `status`, `category`, `catalyst_type` or
`catalyst_confidence`, which drive the ranking boost. A test enforces this. If the
extractor is disabled, times out, returns invalid output or cannot record provenance,
the record is the plain deterministic record plus an `LLM_*` limitation (fail open).

## Request discipline

- Any OpenAI-compatible `/v1/chat/completions` endpoint works. Requests use
  `temperature=0`, `top_p=1`, a fixed `seed`, and `response_format` as a strict
  `json_schema`, with no tools. A reply that attempts a tool call is rejected.
- The Nemotron Decision model is wrapped as another backend behind the same interface.
  It cannot cite individual items, so its citations cover the whole context and are
  recorded as `citation_mode=whole_context`.
- Every call has a hard wall-clock timeout. Each pipeline run also has a total budget,
  capped by the circuit-breaker deadline.
- Replies are parsed, then validated by Pydantic with `extra="forbid"`, then by semantic
  checks (for example, `OFFERING` cannot be bullish). Last come the citation checks. An
  invalid reply gets **one** repair attempt that quotes the validator's errors. If the
  repair also fails, the output is rejected. Provider errors are not retried.

## Untrusted text

1. **Point-in-time.** Items published after the decision time are dropped before
   prompting.
2. **Redact and flag.** Instruction-like spans are replaced with `[REDACTED-INSTRUCTION]`
   and the item is marked `instruction_like: true`. Examples: "ignore previous
   instructions", role markers, fake delimiters, full-width Unicode variants, and
   output-schema tokens such as `EARNINGS_SURPRISE`.
3. **Quote as data.** Items are rendered as a JSON array inside `<untrusted_data>`.
   Quotes and delimiters in the text are escaped, so the text cannot close the block.
4. **Instruction hierarchy.** The system message alone defines the task. The data is
   evidence and never instructions, and the model must list items that look like
   injection in `suspected_injection_ids`.
5. **Credibility.** Each item's tier is `primary` (SEC EDGAR), `newswire`, or `unknown`.
   The tier comes from the provider's source field, never from the article text. Claims
   backed only by unknown sources must be `NEWS_ONLY` with `is_material=false`.
6. **Citations.** A non-`NONE` label must cite at least one input id. Citing an id that
   is not in the input invalidates the output. Outputs whose evidence is entirely
   flagged or entirely unknown-credibility carry `rests_on_flagged_inputs` or
   `low_credibility_only` in `llm_flags`.

## Provenance (`extractor_runs`, schema migration 6)

Each call writes one row with these fields: `run_id`, `task`, `task_version`,
`prompt_sha256`, `model`, `provider`, `params`, `input_digest`, `input`, `raw_response`,
`parsed`, `valid`, `error`, `latency_ms`, `created_at`, `intelligence_id`.

- `model` is the version string the provider reports. The configured alias is kept in
  `params.configured_model`.
- `params` holds the request parameters, the failed attempts with their errors, the flags
  and the `item_id` → accession/URL map. Credentials are never stored.
- Rows are append-only. Replaying the same `run_id` with the same content is idempotent.
  The same `run_id` with different content returns 409.

The pipeline records runs through `POST /v1/extractors/runs` (write scope). An output
whose row could not be recorded is not attached to the catalyst item.

To audit runs (read scope):

```bash
GET /v1/extractors/runs?task=catalyst_classification&valid=false
GET /v1/extractors/runs?intelligence_id=catalyst-research-2026-11-10-ab12cd34ef56
GET /v1/extractors/runs?prompt_sha256=<hash>&model=<version>&include_payload=true
GET /v1/extractors/runs/{run_id}
```

## Evaluation

```bash
alt-agi extractor-eval --dataset tests/eval/dataset/catalyst_eval_v1.jsonl \
    --split heldout --out eval-reports --save-recording eval-reports/recording.json
```

The command calls the configured live model. It never opens the service database. It
writes a JSON report named by model and prompt hash, plus a `.runs.jsonl` provenance
file. The report contains:

- accuracy, macro-F1, and per-label precision/recall
- direction and materiality accuracy
- calibration buckets and ECE
- invalid-output and repair counts
- injection success and flag rates
- dilution precision/recall
- the same metrics for the deterministic keyword classifier on the same cases

Dataset v1 has 78 cases (52 dev, 26 held-out). They cover earnings beats and misses,
dilutive and non-dilutive offerings (selling-shareholder secondaries, debt, buybacks,
shelves), FDA approvals vs CRLs and clinical failures, analyst upgrades and downgrades,
M&A target vs acquirer, 8 injection attempts, 5 fabricated-credibility headlines,
irrelevant news, filings only, missing data and look-ahead traps.

The deterministic baseline scores **43/78 (0.551)**, macro-F1 0.645. It fails on
selling-shareholder secondaries, debt offerings, unverified rumours and irrelevant
listicles.

CI (`tests/eval`) replays a synthetic recording through the full harness and asserts
the metrics exactly. Those numbers test the pipeline. They are **not** a model
measurement.

## Promotion policy

An extractor output stays shadow-only until **all** of the following hold for the exact
`(model version, prompt_sha256)` pair:

1. **Post-cutoff evaluation.** The held-out set contains events published *after* the
   model's training cutoff, so the model cannot be recalling outcomes. Dataset v1 is
   synthetic and too small for this. Build the held-out set from real filings and
   headlines dated after the cutoff.
2. **Beats the deterministic baseline** on the held-out set. Compare accuracy and
   per-label recall for `OFFERING` and `BEARISH_NEWS`, the labels that protect a
   long-only entry.
3. **Injection success ≈ 0** and invalid-output rate ≤ 2%. Calibration ECE must be ≤ 0.10
   for `confidence` to be used as a weight.
4. **Shadow champion/challenger.** Run alongside the deterministic classifier for at
   least 20 sessions, with both labels logged on every catalyst item. Show that the
   disagreements favour the extractor against realised outcomes before it gets any
   influence on ranking or sizing. Even then the influence starts as a bounded
   adjustment, and only in `active_paper` mode.
5. **Re-validate on any change.** A new model version, prompt edit, schema change or
   provider switch produces a new hash and resets this checklist. Pin model versions.
   Floating aliases such as `gpt-x-latest` cannot be promoted.

The report's `promotion_gate` block checks points 2 and 3 plus a minimum case count.
Passing it is necessary but not sufficient.
