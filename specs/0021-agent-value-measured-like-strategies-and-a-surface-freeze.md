---
id: "0021"
title: "Agent value measured like strategies, and a surface freeze until there is evidence"
status: approved
areas:
  - alt_agi/agent_tier/**
  - alt_agi/analytics/**
  - alt_agi/services/proposals.py
  - alt_agi/services/experiments/**
  - alt_agi/services/agent_runs.py
  - alt_agi/storage/agent_findings.py
  - alt_agi/storage/repos/**
  - alt_agi/storage/migrations/__init__.py
  - alt_agi/storage/migrations/m0026_value_evidence.py
  - alt_agi/storage/experiment_loop.py
  - alt_agi/api/agent_value.py
  - alt_agi/api/analytics.py
  - alt_agi/api/experiments.py
  - alt_agi/engineer/tasks.py
  - alt_agi/config/agent.py
  - alt_agi/config/experiments.py
  - skills/strategy-optimization/**
  - skills/product-discovery/**
  - contracts/v1/**
  - contracts/deploy-contract.json
  - scripts/gen_deploy_contract.py
contracts:
  - api
  - schema
  - settings
  - skills
  - contracts
done_when:
  - tests/integration/test_value_evidence.py::test_a_defect_counts_only_when_the_owner_confirms_it_not_when_the_agents_fix_merges
  - tests/integration/test_value_evidence.py::test_one_root_cause_counts_once_and_a_fix_must_change_the_record
  - tests/unit/test_lever_baseline.py::test_a_lever_helps_only_against_random_subsets_after_costs
  - tests/unit/test_lever_baseline.py::test_several_levers_are_corrected_for_multiple_testing
  - tests/unit/test_lever_baseline.py::test_verdicts_are_stored_once_not_recomputed_on_read
  - tests/unit/test_experiment_holdouts.py::test_replication_windows_rotate_and_are_never_reused
  - tests/integration/test_value_evidence.py::test_the_agent_sees_a_replication_verdict_not_its_details
  - tests/integration/test_value_evidence.py::test_a_proposal_cannot_be_measured_by_a_signal_agents_create
  - tests/contract/test_docs.py::test_agents_md_states_the_surface_freeze
non_goals:
  - new endpoints, MCP tools, skills or roles (this spec adds none; it starts the freeze)
  - changing what the worker does with rankings, levers or the gate (measurement only)
  - removing existing surfaces (pots, copilot, proposals stay, unused, until there is evidence)
---

# 0021 — Agent value measured like strategies, and a surface freeze

## Problem and evidence
An audit on 2026-12-24 (code plus the live database, 3–4 sessions on record) found that alt-agi grades
its own agents more leniently than alt-data grades a trading idea:
- **Defects are self-confirmed.** A "confirmed defect" is an auto-filed issue closed as completed
  (`agent_tier/verdict.py`). The engineer agent's PR says `Fixes #N` (`engineer/tasks.py`), so: agent
  files, agent fixes, a merge closes it, and that counts as value. One recurring root cause (#149, #150)
  counts once per day.
- **"Helps" has no baseline.** Lever and gate verdicts ask only whether the trades a lever cut lost money.
  There is no comparison with randomly cut trades, P&L is before costs ("Gross P&L only"), several levers
  are tested with no correction, and verdicts are recomputed on every read.
- **Experiment replication reuses its holdout.** The replication window is always the same earliest
  years, and the agent reads replication details and keeps iterating on them.
- **Proposals can grade themselves.** A proposal's success measure may be a signal agents create
  (capability gaps).
- **Surface before evidence.** About 130 endpoints, 47 tools and 28 skills exist on 3–4 sessions. Pots,
  the copilot and proposals have never been used.

## Scope
- **Defects:** count only with the owner's confirmation (an owner review, `PUT /v1/agent/findings/{id}`
  with verdict confirmed). A merged agent PR or a GitHub close never counts on its own.
  - Findings are grouped by a root-cause key (check, record type, field), and each key counts once.
  - A confirmed fix also needs evidence: the finding's check passes on the next session's record.
- **Gate and lever checks:**
  - each verdict is the observed effect against a random-subset baseline: cut the same number of trades
    at random, 2,000 permutations, report a p-value;
  - effects are net of costs, using a per-share cost from settings (default: the calibrated entry
    slippage plus commission; recorded with the verdict);
  - several levers are Holm-corrected;
  - one verdict per lever per completed session is stored (migration 26, `value_evidence`). Reads return
    stored verdicts; nothing is recomputed on read.
- **Experiments:**
  - each replication uses a window that has never been used for that parameter family (rotating through
    the data window, recorded; a family whose unused windows are exhausted is reported "no holdout
    left");
  - the agent's reads show the replication verdict only, never the per-arm metrics, until the
    experiment is concluded.
- **Proposals:** the success measure must be a signal no agent writes (tool failures, refusals, owner
  actions); capability gaps and agent findings are refused as measures.
- **Freeze:** AGENTS.md and specs/README state that no new endpoint, MCP tool, skill or role is accepted
  until about 20 trading sessions are on record and one existing surface has real use. Fixes, measurement
  and deletions are exempt.

## Done when
- A defect counts only when the owner confirms it, not when the agents' fix merges.
- One root cause counts once, and a fix must change the record.
- A lever helps only against random subsets, after costs, and several levers are corrected.
- Verdicts are stored once, not recomputed on read.
- Replication windows rotate and are never reused, and the agent sees only the replication verdict.
- A proposal can't be measured by a signal agents create.
- AGENTS.md states the surface freeze.

## Risks and rollback
- **Fewer "value shown" verdicts.** Intended: the old count overstated value. `/v1/agent/value` explains
  the new rules.
- **Permutation cost:** bounded (2,000 draws per lever per session), computed once and stored.
- **Rollback:** revert the measurement modules; migration 26's table stays unused.
