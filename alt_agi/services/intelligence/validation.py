"""Validation of an intelligence body (422 ``{"errors": [...]}``), in the documented order:
required fields, validity window, status, source type / environment, the contract model,
typed-output type, evidence (unique ids, no future evidence, schema), typed-output contract."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import ValidationError

from alt_agi.contracts.core import EvidenceEntry, IntelligenceRecord, SourceType
from alt_agi.contracts.registry import TYPED_OUTPUT_SPECS, typed_output_model
from alt_agi.storage.duckdb_repositories import ENVIRONMENT_BOUND_SOURCE_TYPES

# Every registered typed output, plus "" (no typed output).
VALID_TYPED_OUTPUT_TYPES = set(TYPED_OUTPUT_SPECS) | {""}

_VALID_SOURCE_TYPES = {st.value for st in SourceType}
_VALID_STATUSES = ("COMPLETE", "INSUFFICIENT_DATA")
_RECOMMENDATION_TYPES = ("StrategyProfileRecommendation", "ExecutionProfileRecommendation")
_REQUIRED_FIELDS = ("intelligence_id", "skill_name", "as_of", "valid_until", "status")
_CONTEXT_STRING_FIELDS = (
    "installation_id",
    "environment",
    "account_ref",
    "strategy_id",
    "strategy_version",
    "config_digest",
    "data_feed",
)


def parse_ts(v: str) -> datetime:
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


def _context(body: dict[str, Any]) -> dict[str, Any]:
    ctx = body.get("context")
    return ctx if isinstance(ctx, dict) else {}


def validate_typed_output(typed_output_type: str, typed_output: Any, errors: list[str]) -> None:
    """Validate typed_output against the declared Pydantic model (COMPLETE records only).

    Uses contracts/core.py models — the same schemas exported to contracts/v1/*.json.
    Pydantic v2 model_validate handles string→datetime coercion automatically.
    """
    model_cls = typed_output_model(typed_output_type)
    if model_cls is None:
        return  # unknown or empty type — outer validation already flagged it

    if not isinstance(typed_output, dict):
        errors.append(f"typed_output must be a JSON object for typed_output_type={typed_output_type!r}")
        return

    try:
        model_cls.model_validate(typed_output)
    except Exception as exc:
        msg = str(exc)
        if len(msg) > 300:
            msg = msg[:300] + "..."
        errors.append(f"typed_output does not conform to {typed_output_type} schema: {msg}")


def _or_default(body: dict[str, Any], key: str, default: Any) -> Any:
    return body.get(key) if body.get(key) is not None else default


def normalized_record(body: dict[str, Any]) -> dict[str, Any]:
    """Apply the API's documented defaults so the body can be validated by the
    IntelligenceRecord contract model (the same model exported to contracts/v1)."""
    ctx = dict(_context(body))
    for f in _CONTEXT_STRING_FIELDS:
        if ctx.get(f) is None:
            ctx[f] = ""
    return {
        **body,
        "producer_run_id": body.get("producer_run_id") or "",
        "skill_version": body.get("skill_version") or "",
        "model_id": body.get("model_id") or "deterministic",
        "context": ctx,
        "input_snapshot_ids": _or_default(body, "input_snapshot_ids", []),
        "evidence": _or_default(body, "evidence", []),
        "findings": _or_default(body, "findings", []),
        "metrics": _or_default(body, "metrics", {}),
        "summary": body.get("summary") or "",
        "limitations": _or_default(body, "limitations", []),
    }


def _required_field_errors(body: dict[str, Any]) -> list[str]:
    return [f"Missing required field: {f}" for f in _REQUIRED_FIELDS if not body.get(f)]


def _validity_window(body: dict[str, Any]) -> tuple[datetime | None, list[str]]:
    """(as_of when the window is valid, errors) for as_of / valid_until."""
    as_of = body.get("as_of", "")
    valid_until = body.get("valid_until", "")
    if not (as_of and valid_until):
        return None, []
    try:
        ao = parse_ts(as_of)
        vu = parse_ts(valid_until)
    except (ValueError, TypeError, AttributeError):
        return None, ["as_of and valid_until must be ISO 8601 timestamps"]
    if ao.tzinfo is None or vu.tzinfo is None:
        return None, ["as_of and valid_until must be timezone-aware"]
    if vu <= ao:
        return None, ["valid_until must be after as_of"]
    return ao, []


def environment_consistency_errors(source_type: str, environment: str) -> list[str]:
    """LIVE_ACTUAL must be written for environment=live, PAPER_ACTUAL for paper,
    and an account-scoped environment may not carry the other actual type."""
    required_env = ENVIRONMENT_BOUND_SOURCE_TYPES.get(source_type)
    if required_env and environment != required_env:
        return [f"context.source_type {source_type} requires context.environment={required_env!r}, got {environment!r}"]
    return []


def _source_type_errors(body: dict[str, Any]) -> list[str]:
    """source_type is required and must agree with the trading environment so the
    read-side isolation (LIVE_ACTUAL⇔live, PAPER_ACTUAL⇔paper) cannot be bypassed."""
    ctx = _context(body)
    ctx_source_type = ctx.get("source_type") or ""
    if not ctx_source_type:
        return ["Missing required field: context.source_type"]
    if ctx_source_type not in _VALID_SOURCE_TYPES:
        return [
            f"context.source_type {ctx_source_type!r} is not a valid SourceType; "
            f"must be one of {sorted(_VALID_SOURCE_TYPES)}"
        ]
    return environment_consistency_errors(ctx_source_type, ctx.get("environment") or "")


def _pydantic_errors(exc: ValidationError) -> list[str]:
    out = []
    for e in exc.errors():
        loc = ".".join(str(part) for part in e["loc"])
        out.append(f"{loc}: {e['msg']}" if loc else e["msg"])
    return out


def _contract_model_errors(body: dict[str, Any]) -> list[str]:
    """Contract-model validation (types, nested evidence, non-finite metrics, ...)."""
    try:
        IntelligenceRecord.model_validate(normalized_record(body))
    except ValidationError as exc:
        return _pydantic_errors(exc)
    return []


def _typed_output_type_errors(status: Any, tot: Any) -> list[str]:
    errors = []
    if tot not in VALID_TYPED_OUTPUT_TYPES:
        errors.append(f"Unsupported typed_output_type: {tot!r}")
    # Reject recommendations from INSUFFICIENT_DATA records
    if status == "INSUFFICIENT_DATA" and tot in _RECOMMENDATION_TYPES:
        errors.append(f"typed_output_type {tot!r} cannot be published from an INSUFFICIENT_DATA record")
    return errors


def _future_evidence_errors(evidence: Any, as_of_dt: datetime) -> list[str]:
    errors = []
    for ev in evidence:
        if not isinstance(ev, dict):
            continue
        ev_obs = ev.get("observed_at", "")
        if not ev_obs:
            continue
        try:
            ev_ts = parse_ts(ev_obs)
        except (ValueError, TypeError):
            errors.append(f"evidence {ev.get('evidence_id')!r}: observed_at must be ISO 8601 timestamp")
            continue
        if ev_ts.tzinfo is None:
            errors.append(f"evidence {ev.get('evidence_id')!r}: observed_at must be timezone-aware")
        elif ev_ts > as_of_dt:
            errors.append(
                f"evidence {ev.get('evidence_id')!r}: observed_at ({ev_obs}) is after as_of — future evidence rejected"
            )
    return errors


def _evidence_schema_errors(evidence: Any) -> list[str]:
    """Validate evidence entries against EvidenceEntry (required fields, timestamp format)."""
    errors = []
    for ev in evidence:
        if not isinstance(ev, dict):
            errors.append("evidence list contains a non-dict entry")
            continue
        try:
            EvidenceEntry.model_validate(ev)
        except ValidationError as exc:
            eid = ev.get("evidence_id", "<unknown>")
            errors += [f"evidence {eid!r}: {'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
    return errors


def _evidence_errors(evidence: Any, as_of_dt: datetime | None) -> list[str]:
    """Unique evidence ids, no future evidence, every entry an EvidenceEntry."""
    errors = []
    ev_ids = [e.get("evidence_id") for e in evidence if isinstance(e, dict)]
    if len(ev_ids) != len(set(ev_ids)):
        errors.append("Duplicate evidence_id in evidence list")
    if as_of_dt is not None:
        errors += _future_evidence_errors(evidence, as_of_dt)
    return errors + _evidence_schema_errors(evidence)


def _ranking_entry_errors(rankings: list[Any]) -> list[str]:
    errors = []
    symbols = [r.get("symbol") for r in rankings if isinstance(r, dict)]
    if len(symbols) != len(set(symbols)):
        errors.append("CandidateRanking.rankings contains duplicate symbols")
    for r in rankings:
        if not isinstance(r, dict):
            continue
        cr = r.get("contextual_rank")
        if cr is not None and (not isinstance(cr, int) or cr < 1):
            errors.append(f"CandidateRanking.rankings[{r.get('symbol')}].contextual_rank must be a positive integer")
    return errors


def _candidate_ranking_errors(typed_out: Any) -> list[str]:
    """Contract for a COMPLETE CandidateRanking (the worker sizes from it)."""
    if not isinstance(typed_out, dict):
        return ["COMPLETE CandidateRanking requires a valid typed_output dict"]
    errors = []
    if not typed_out.get("candidate_snapshot_id"):
        errors.append("CandidateRanking.candidate_snapshot_id required")
    if typed_out.get("completeness") not in ("COMPLETE", "PARTIAL", "INSUFFICIENT"):
        errors.append("CandidateRanking.completeness must be COMPLETE, PARTIAL, or INSUFFICIENT")
    rankings = typed_out.get("rankings", [])
    if not isinstance(rankings, list):
        return [*errors, "CandidateRanking.rankings must be a list"]
    return errors + _ranking_entry_errors(rankings)


def _typed_output_errors(status: Any, tot: Any, typed_output: Any) -> list[str]:
    if status != "COMPLETE":
        return []
    errors = _candidate_ranking_errors(typed_output) if tot == "CandidateRanking" else []
    # A COMPLETE record must carry its typed output — consumers act on it.
    if typed_output is None:
        errors.append("COMPLETE records require a non-null typed_output")
    elif tot:
        validate_typed_output(tot, typed_output, errors)
    return errors


def validate_record(body: dict[str, Any]) -> list[str]:
    """Every 422 error for an intelligence body, in the documented order."""
    errors = _required_field_errors(body)
    as_of_dt, window_errors = _validity_window(body)
    errors += window_errors
    status = body.get("status", "")
    if status not in _VALID_STATUSES:
        errors.append(f"status must be COMPLETE or INSUFFICIENT_DATA, got {status!r}")
    errors += _source_type_errors(body)
    if not errors:
        errors += _contract_model_errors(body)
    tot = body.get("typed_output_type", "")
    errors += _typed_output_type_errors(status, tot)
    errors += _evidence_errors(body.get("evidence", []), as_of_dt)
    return errors + _typed_output_errors(status, tot, body.get("typed_output"))
