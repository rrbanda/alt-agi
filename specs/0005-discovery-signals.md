---
id: "0005"
title: "Agent office: capability gaps, product signals, proposals and outcome verdicts"
status: approved
areas:
  - alt_agi/services/signals.py
  - alt_agi/services/proposals.py
  - alt_agi/storage/repos/signals.py
  - alt_agi/storage/migrations/m0024_product_signals.py
  - alt_agi/storage/migrations/__init__.py
  - alt_agi/api/signals.py
  - alt_agi/mcp_server/research_tools.py
  - alt_agi/mcp_server/server.py
  - alt_agi/agent_tier/tool_failures.py
  - alt_agi/main.py
  - agent-profiles/hermes/**
  - alt_agi/contracts/advisory.py
  - contracts/v1/**
  - contracts/deploy-contract.json
contracts:
  - api
  - mcp
  - schema
  - hermes
  - contracts
done_when:
  - tests/integration/test_discovery_signals.py::test_an_agent_reports_a_capability_gap_in_its_run
  - tests/integration/test_discovery_signals.py::test_signals_group_gaps_failures_friction_and_unmeasured
  - tests/integration/test_discovery_signals.py::test_a_proposal_is_grounded_deduplicated_and_remembers_rejections
  - tests/integration/test_discovery_signals.py::test_a_shipped_proposal_gets_an_outcome_verdict
  - tests/integration/test_discovery_signals.py::test_signals_and_proposals_are_mcp_read_tools
non_goals:
  - the product-discovery skill (spec 0007)
  - filing GitHub issues (the existing host issue filer, later)
---

# 0005 — Discovery signals (spec 0001 tasks D1–D2)

## Problem and evidence
- The owner doesn't want to be the source of features ("it needs to self-learn and propose").
- The evidence already exists but is scattered: tool failures, refusals, approval health,
  `not_measured`, findings.
- Agents have no way to say "the person asked for X and I can't".

## Scope
- **`report_capability_gap(what, why, evidence_ids)`:** an MCP tool any agent may call inside a run;
  stored in a ledger (migration 24).
- **`GET /v1/product/signals?window_days`:** gaps, tool failures by class, refusals by code,
  unverified runs, approval health, `not_measured` and data gaps, findings; grouped with counts and
  record ids.
- **Proposals ledger:**
  - each proposal is a grounded AdvisoryAnalysis (kind `PRODUCT_PROPOSAL`) with a success measure tied
    to a signal;
  - the owner's decision (approve / park / reject plus reason);
  - deduplication by normalised hash;
  - after release, an outcome verdict (IMPROVED / NO_EFFECT) on its signal over a set window.
- **MCP read tools** `get_product_signals(window_days)` and `list_product_proposals(status)`: the
  same data as the endpoints, recorded in the run's evidence ledger, so `product-discovery`
  (spec 0007) can cite signal records and see rejected ideas. `contracts/deploy-contract.json` is
  regenerated for the new tools.

## Risks and rollback
Additive. Proposals never change code or config; they are records and cards.
