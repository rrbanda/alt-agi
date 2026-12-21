"""Tool-failure telemetry: failure signatures without values (agent_tier/tool_failures.py)."""

from __future__ import annotations

from alt_agi.agent_tier.tool_failures import _KNOWN_TOOL_LABELS, error_class

PYDANTIC = (
    "Error executing tool publish_advisory_analysis: 2 validation errors for publish_advisory_analysisArguments\n"
    "checks.6.check\n  String should have at most 300 characters [type=string_too_long, input_value='Scan...', "
    "input_type=str]\nchecks.7.check\n  String should have at most 300 characters [type=string_too_long]"
)
GROUNDING = (
    "Error executing tool publish_advisory_analysis: alt-agi POST /v1/intelligence → HTTP 422: "
    '{"errors": ["observations[2].statement: number(s) [\'0.2624974952\', \'6\'] do not appear in the evidence '
    "it cites ['ev_23c633226690_25_f38e5cfe801094cc']\"]}"
)


def test_error_class_strips_values_ids_numbers_and_path_ids():
    assert error_class("Error executing tool get_market_data: kind=sec-filings takes exactly one symbol") == (
        "kind=sec-filings takes exactly one symbol"
    )
    assert error_class(PYDANTIC) == "validation: checks.N.check: string_too_long"
    cls = error_class(GROUNDING)
    assert cls.startswith("http422 POST /v1/intelligence: observations[].statement") and "ev_" not in cls
    assert error_class(GROUNDING.replace("0.2624974952", "17.5").replace("[2]", "[0]")) == cls
    nf = 'alt-agi GET /v1/intelligence/market-regime-2026-12-18 → HTTP 404: {"detail": "not found"}'
    assert error_class(nf) == "http404 GET /v1/intelligence/{id}: not found"
    assert error_class(nf.replace("market-regime-2026-12-18", "no-such-record")) == error_class(nf)
    assert error_class("") == "unknown error"


# Spec 0003's read tools: alt_agi/agent_tier/tool_failures.py (a hotspot) is outside that spec's areas,
# so their failures are labelled "other" until the integrator adds them to _KNOWN_TOOL_LABELS.
_PENDING_LABELS = frozenset({"get_briefing", "get_role_scorecards"})


def test_every_mcp_tool_has_a_metric_label():
    from alt_agi.mcp_server.server import TOOL_NAMES

    assert set(TOOL_NAMES) - _PENDING_LABELS <= _KNOWN_TOOL_LABELS
