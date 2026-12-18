"""Evidence grounding for agent runs.

Modules: ``entries`` (ledger access, rendering, calc closure), ``run_scope`` (the run a
record must belong to), ``exposure`` (public data scope + leak guard), ``claims``
(per-finding environments), ``grounding`` (number matching) and ``checks`` (write checks
and run verification). This package re-exports their public names.

The agent never writes its own evidence. While an alt-agi agent run is active, every
MCP read tool call is recorded in the run's evidence ledger (storage/evidence_ledger.py)
under a server-minted id that is returned to the agent with the tool result. Publish
tools cite those ids only, and:

* the stored record's ``evidence[]`` is rendered by the server from the ledger
  (source, reference, observed_at, payload digest) — ``render_evidence``;
* the REST layer re-checks every agent-principal write against the ledger
  (``check_write``): unknown ids, ids minted in another run, claims with empty
  grounding, evidence entries that do not match the ledger and reviewed record ids
  that exist in neither ``intelligence`` nor ``snapshots`` are rejected (422);
* run verification re-checks every record the run produced (``run_grounding_problems``).

Run scope (H2/M3, ``scope_errors``): every agent record must match the run that produced
it — skill_name = the run's skill, an analysis_kind / typed output the skill is
expected to produce (agent_tier/skill_outputs.py), context.session_date = the run's
session date, strategy_id = the run's strategy, and environment = the run's account
environment, or ``public`` only for public-review skills whose cited evidence is all
public (``entry_is_public``).

Numbers (H2, ``number_errors``): every number written in an AdvisoryAnalysis summary
must appear in the payload of evidence the record cites, and every number in an
observation / disagreement / hypothesis statement must appear in the evidence that
claim cites (``grounded_in``). A text number matches a payload value when the value
rounded to the text's precision equals it. Accepted formats: thousands separators,
signs, ``$``, ``%`` (with or without a space; also a fraction × 100), ``bps`` / ``basis
points`` (also a fraction × 10000; a ≥4-place text fraction also matches bps / 10000),
scale words ``k/K/thousand``, ``M/mn/million``, ``B/bn/billion``, ``trillion`` (text
precision applies in the scaled unit: "1.2 million" ↔ 1,234,567). Plain integers ≤ 10
(counts: "3 trades") need an exact integer-valued number or list length in the cited
payload — not a rounding of a decimal nor a digit inside an id/date string. A number
followed by a time unit (minutes, hours, days, sessions, bars, …) is also accepted when
it equals a number in the run's args (configured windows such as "first 15 minutes").
Cited calc entries credit only their ``result`` and the recorded values of their
``ref`` inputs — never expression literals or ``given`` inputs — and a calc with any
given input / flagged constant (or over such a calc) credits no result at all
(``calc_tainted``). For other tools, values of ``given`` inputs are not credited.
Not checked: ISO dates, clock times, identifiers (ALT-ORB-01, 8-K, ev_ ids), index
names (S&P 500, Nasdaq-100, Russell 2000), the unit constants 0/1/2/100/252/365/10000,
hypothesis ``test_plan``, ``open_questions`` and ``limitations``. ExecutionAnalysis
numbers must equal the ``analytics`` of a cited ``get_execution_analytics`` evidence entry.
SESSION_DEBRIEF ``trade_explanations`` ("explain my day") are checked against the cited
TRADE_OUTCOME read — see agent_tier/trade_explanations.py. A COPILOT_ANSWER's proposals,
fragments and numbers are checked by agent_tier/copilot.py.
"""

from __future__ import annotations

from alt_agi.agent_tier.evidence.entries import (
    RECORD_READ_TOOLS,
    evidence_closure,
    given_inputs,
    ledger,
    render_evidence,
)
from alt_agi.agent_tier.evidence.exposure import (
    DEFECT_FREE_TEXT_FIELDS,
    RunExposure,
    all_public,
    claim_is_public,
    claim_text_leaks,
    claim_texts,
    entry_is_public,
    run_exposure,
    text_tokens,
)
from alt_agi.agent_tier.evidence.run_scope import (
    RunScope,
    default_environment,
    default_strategy,
    load_run_scope,
    scope_errors,
    scope_from_row,
)
from alt_agi.agent_tier.evidence.claims import claim_environments
from alt_agi.agent_tier.evidence.grounding import (
    CLAIM_FIELDS,
    DEFECT_TEXT_FIELDS,
    EXECUTION_NUMERIC_FIELDS,
    SMALL_COUNT_MAX,
    PayloadValues,
    TextNumber,
    _unsupported,
    _values_for,
    calc_tainted,
    entry_values,
    execution_number_errors,
    number_errors,
    number_supported,
    payload_numbers,
    payload_values,
    text_numbers,
)
from alt_agi.agent_tier.evidence.checks import (
    audit_errors,
    check_experiment,
    check_experiment_result,
    check_intelligence,
    check_write,
    run_grounding_problems,
)

__all__ = [
    "CLAIM_FIELDS",
    "DEFECT_FREE_TEXT_FIELDS",
    "DEFECT_TEXT_FIELDS",
    "EXECUTION_NUMERIC_FIELDS",
    "RECORD_READ_TOOLS",
    "SMALL_COUNT_MAX",
    "PayloadValues",
    "RunExposure",
    "RunScope",
    "TextNumber",
    "_unsupported",
    "_values_for",
    "all_public",
    "audit_errors",
    "calc_tainted",
    "check_experiment",
    "check_experiment_result",
    "check_intelligence",
    "check_write",
    "claim_environments",
    "claim_is_public",
    "claim_text_leaks",
    "claim_texts",
    "default_environment",
    "default_strategy",
    "entry_is_public",
    "entry_values",
    "evidence_closure",
    "execution_number_errors",
    "given_inputs",
    "ledger",
    "load_run_scope",
    "number_errors",
    "number_supported",
    "payload_numbers",
    "payload_values",
    "render_evidence",
    "run_exposure",
    "run_grounding_problems",
    "scope_errors",
    "scope_from_row",
    "text_numbers",
    "text_tokens",
]
