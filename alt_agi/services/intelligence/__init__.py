"""Intelligence record use cases: publish (validate → authorise → store → notify) and reads.

``publish_intelligence`` is the whole ``POST /v1/intelligence`` rule set, split into
single-purpose steps that run in exactly the order the router used to run them (so every
error body and status is unchanged — tests/golden pin them):

1. ``validate_record`` — field, timestamp, source-type, contract-model, evidence and
   typed-output checks (422 ``{"errors": [...]}``).
2. ``stamp_market_wide`` — market-wide PUBLIC_OBSERVATION records get ``__market__``; any
   other record may not claim it (422).
3. environment access for the record (403 ``ENVIRONMENT_FORBIDDEN``).
4. ``check_input_snapshots`` — referenced snapshots exist, share the strategy, are not
   quarantined (422; 503 on a read failure).
5. producer rules — the ``deterministic`` claim (403), provenance / evidence grounding
   (422), operational typed outputs (403).
6. idempotent replay short-circuit, then ``check_supersession`` (scope + ownership, 422).
7. insert (``ConflictError`` → 409), SSE events, the optional advisory hook.
"""

from alt_agi.services.intelligence.publish import (
    AdvisoryHook,
    Producer,
    PublishIntelligence,
    PublishOutcome,
    check_supersession,
    intelligence_row,
    may_supersede,
    preflight_intelligence,
    publish_intelligence,
    stamp_market_wide,
)
from alt_agi.services.intelligence.queries import (
    ExportQuery,
    HistoryQuery,
    IntelligenceQuery,
    export_rows,
    get_intelligence,
    intelligence_history,
    list_intelligence,
    parse_known_at,
    premarket_scan,
    skill_coverage,
)
from alt_agi.services.intelligence.validation import (
    VALID_TYPED_OUTPUT_TYPES,
    environment_consistency_errors,
    normalized_record,
    parse_ts,
    validate_record,
    validate_typed_output,
)

__all__ = [
    "VALID_TYPED_OUTPUT_TYPES",
    "AdvisoryHook",
    "ExportQuery",
    "HistoryQuery",
    "IntelligenceQuery",
    "Producer",
    "PublishIntelligence",
    "PublishOutcome",
    "check_supersession",
    "environment_consistency_errors",
    "export_rows",
    "get_intelligence",
    "intelligence_history",
    "intelligence_row",
    "list_intelligence",
    "may_supersede",
    "normalized_record",
    "parse_known_at",
    "parse_ts",
    "preflight_intelligence",
    "premarket_scan",
    "publish_intelligence",
    "skill_coverage",
    "stamp_market_wide",
    "validate_record",
    "validate_typed_output",
]
