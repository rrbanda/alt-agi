---
id: "0003"
title: "Agent office: /v1/briefing, deliverable deadlines, role scorecards, read principals"
status: approved
areas:
  - alt_agi/services/briefing.py
  - alt_agi/services/deliverables.py
  - alt_agi/services/scorecards.py
  - alt_agi/api/briefing.py
  - alt_agi/api/auth.py
  - alt_agi/config/roles.py
  - alt_agi/config/auth.py
  - alt_agi/main.py
  - alt_agi/mcp_server/research_tools.py
  - alt_agi/mcp_server/server.py
  - alt_agi/mcp_server/models.py
  - contracts/deploy-contract.json
contracts:
  - api
  - settings
  - mcp
  - contracts
done_when:
  - tests/integration/test_briefing.py::test_the_briefing_and_scorecards_are_mcp_read_tools
  - tests/integration/test_briefing.py::test_a_day_s_briefing_lists_decisions_with_deadline_and_safe_default
  - tests/integration/test_briefing.py::test_a_missed_deliverable_is_reported
  - tests/integration/test_briefing.py::test_role_scorecards_cover_timeliness_quality_and_spend
  - tests/integration/test_briefing.py::test_chief_reads_everything_and_holmesgpt_only_ops_facts
non_goals:
  - posting to Mattermost (alt-infra I2 renders it)
  - the chief-brief narrative (spec 0007)
---

# 0003 — Briefing and accountability (spec 0001 tasks B1–B4)

## Problem and evidence
The 09:00 digest is ops-only. alt-agi's decisions and items are invisible unless asked for:
- pots due;
- re-confirmations;
- drawdown hits;
- experiment PRs;
- the readiness card;
- unreviewed findings;
- Hermes cards waiting.

Nothing reports a missed agent deliverable as missed, and nothing measures agents like staff.

## Scope
- **`GET /v1/briefing?session_date&role`** (deterministic, no LLM):
  - `decisions[]` with what, why, deadline, safe default ("do nothing") and links;
  - `info[]` per role;
  - readable by the run-reader (alt-infra bridge) and the new `chief` principal.
- **Deliverables:** each scheduled job's deadline (from roles.yaml, spec 0002) against agent runs →
  on time / late / missed, listed in the briefing.
- **`GET /v1/agent/roles/scorecard?window_days`:** per role, on time, verified rate, findings
  confirmed, experiment verdicts, approval health and tokens.
- **Principals:**
  - `chief`: read-only across alt-agi;
  - `holmesgpt`: a confined role for ops facts (session today, freshness, pipeline, agent status,
    positions at risk), wired by alt-infra I6.
- **MCP read tools** `get_briefing(session_date, role)` and `get_role_scorecards(window_days)`: the
  same data as the two endpoints, recorded in the run's evidence ledger like every read, so
  `chief-brief` and `staff-review` (spec 0007) can cite their numbers. `contracts/deploy-contract.json`
  is regenerated for the new tools and settings.

## Risks and rollback
Read-only additions. Removing a principal from the settings turns it off.
