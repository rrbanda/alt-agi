# Discovery signals and product proposals

The owner should not have to be the source of features. alt-agi already records the evidence
for what to build next: tool failures, refusals, runs that did not verify, declined chat
actions, data gaps, what it says it does not measure, and agent findings. Spec 0005 puts that
evidence in one place, lets agents say "I was asked for this and cannot do it", and keeps a
ledger of proposals from proposal to outcome. Proposals are records and cards. They never
change code or configuration.

## Capability gaps

An agent calls the MCP tool `report_capability_gap(what, why, evidence_ids)` inside its active
run:

- `what`: the missing capability, in one line;
- `why`: what was asked, what it tried and what stopped it;
- `evidence_ids`: ids from **this run's** evidence ledger (`ev_…`) that show it. Unknown ids or
  ids from another run are refused.

The rules are the same as for every agent write:

- only the agent principal of the active run may report a gap. Outside a run, or as another
  principal, the call is refused;
- any skill may report one, including read-only runs, because a gap report has no domain effect;
- a run may report at most 10 gaps;
- in chat, the tool is on the trusted `altagi_chat_journal` server, so there is no approval prompt.
  It works only inside a `chat-action` run, because it needs an active run;
- an evaluation replay cannot report a gap: the call is refused and nothing is stored. Tool
  failures and runs from evaluation replays are never counted as signals;
- each gap is a row in `agent_capability_gaps` (migration 24) with the run, skill, environment
  and session. The same gap reported in other words (case, punctuation and dates normalised)
  gets the same group key.

## `GET /v1/product/signals?window_days=30`

This endpoint needs read scope. A token with an `environments` list sees only those
environments and public rows. Every signal is grouped by a stable `key`, and each group has
`count`, `record_ids` (the newest 20), `label`, `first_seen` and `last_seen`.

| Signal | What counts | Record ids |
|---|---|---|
| `capability_gaps` | gaps reported by agents, keyed by the normalised `what` | `gap_…` |
| `tool_failures` | failed MCP calls that were not a REST refusal (`tool: error_class`) | `tf_…` |
| `refusals` | failed MCP calls that alt-agi's REST layer refused (HTTP 4xx), keyed by status, path and code | `tf_…` |
| `unverified_runs` | finished agent runs (not chat, not eval) that did not verify (`skill:status`) | `agr_…` |
| `approval_health` | chat actions declined or never written, plus `chat_actions`, `verified` and `approve_rate` | `agr_…` |
| `not_measured` | what alt-agi says it does not measure (static; no occurrences) | — |
| `data_gaps` | records with INSUFFICIENT_DATA, a limitation, or ProfileCheck `data_gaps` | intelligence ids |
| `findings` | agent findings by kind | `fnd_…` |

These are counts, not a verdict.

Agents read the same data with the MCP read tools, and each read is recorded in the run's
evidence ledger, so a proposal can cite it:

- `get_product_signals(window_days, include_full)` is compact by default: the top 10 groups per
  signal, the 5 newest record ids each, and `groups_total`.
- `list_product_proposals(status, limit)` returns each proposal's status, measure, citations,
  `previously_rejected`, decision and outcome. Read it before proposing, so that a rejected idea
  is not repeated without new evidence.

The caller's token environments apply: a public-only principal sees only public rows.

## Proposals

A proposal is an AdvisoryAnalysis with `analysis_kind=PRODUCT_PROPOSAL`, published and grounded
like every advisory record. It carries `product_proposal`:

```json
{
  "title": "Let agents read the Level 2 order book",
  "problem": "…",
  "proposed_change": "…",
  "success_measure": {"signal": "capability_gaps", "key": "3f2a…", "window_days": 14},
  "signal_record_ids": ["gap_…", "gap_…"],
  "grounded_in": ["ev_…"]
}
```

The `product-discovery` skill (@product, spec 0007; Mondays 12:00 ET, retries 13:00 and 14:00)
publishes them with `publish_advisory_analysis(analysis_kind="PRODUCT_PROPOSAL", product_proposal=...)`:
at most three per run; `grounded_in` cites a `get_product_signals` read of the same run, and the
`signal_record_ids` and the success measure (signal, optional group key) must come from it — else a
422 at write time. Its justified no-op (`no_new_signals`) is a full `get_product_signals` read
(`include_full=true`, window ≥ 30 days) whose every record id some proposal of the run's
`list_product_proposals` read already cites.

`services/proposals.py` records every PRODUCT_PROPOSAL record in the `product_proposals` ledger.
It does this on every read, oldest first:

- **Grounding.** Every `signal_record_ids` entry must name a stored signal record, and the
  success measure's signal must have occurred in the `window_days` before the proposal (the
  `baseline`). If either check fails, the proposal is `UNGROUNDED`, and `problems` says why. An
  ungrounded proposal cannot be decided.
- **Environment.** The cited-record check, the baseline and the outcome counts include only the
  proposal's own environment and public rows. A public proposal citing a paper id is
  `UNGROUNDED`. Deduplication compares proposals within the same environment
  only, so a public reader never sees a paper proposal's id or rejection reason.
- **Deduplication.** Proposals are compared by the sha256 of (signal, key, normalised title).
  - A repeat of a live idea is a `DUPLICATE` (`duplicate_of`). The original's `occurrences`
    is 1 plus its stored duplicates, recomputed rather than incremented. The ledger sync runs
    under one lock, so concurrent reads never count a duplicate twice.
  - A repeat of a `REJECTED` idea carries `previously_rejected` (reason, who, when). It stays a
    `DUPLICATE` unless it cites signal records the rejected one did not; then it is `OPEN` again,
    and the earlier rejection is shown next to it.
- **Decision.** The owner decides with
  `POST /v1/product/proposals/{id}/decision {"decision": "approve|park|reject", "reason": "…"}`.
  - Only a UI principal (`ALT_AGI_COPILOT_PRINCIPALS`) or an admin may decide.
  - Agent principals and the proposal's own publisher are refused with 403
    `PROPOSAL_DECISION_FORBIDDEN`.
  - Only `OPEN` or `PARKED` proposals can be decided; anything else returns 409.
- **Release.** When the change ships, `POST /v1/product/proposals/{id}/release {"reference": "<PR / version>"}`
  marks the approved proposal `RELEASED`. The same principal rule applies.
- **Outcome verdict.** `window_days` is at most 45.
  - At release, the measure's count over the `window_days` before the release is frozen, and
    the verdict is `PENDING`.
  - Once the same span after the release has closed, its count is taken once. The verdict is
    `IMPROVED` when that count is below the frozen one, else `NO_EFFECT`. It is stored with
    both counts and windows and never recomputed.
  - Tool failures, finished runs and non-actual intelligence are purged after their retention
    (about 90 days). If the verdict is read later than that after the release, some after-window
    rows may already be gone, so it is marked `INCONCLUSIVE` with the reason rather than
    silently undercounting. Capability gaps and findings are never purged.
  - The product-discovery skill's weekly read keeps verdicts timely.

Reads:

- `GET /v1/product/proposals[?status=]` lists proposals, newest first;
- `GET /v1/product/proposals/{id}` returns one proposal.

Both honour the token's environments (403 `ENVIRONMENT_FORBIDDEN` by id).
