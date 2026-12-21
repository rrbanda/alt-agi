"""Write-side provenance rules for non-deterministic (model/agent) producers.

1. Any intelligence/experiment write whose model_id is not "deterministic" must carry a
   non-empty ``producer_run_id`` — a model output without a run reference cannot be
   audited or reproduced.
2. Writes by an agent principal (``ALT_AGI_AGENT_PRINCIPALS``, default ``hermes``) must
   reference an alt-agi agent run that is currently active (queued/running). The MCP
   server stamps this automatically; a forged, finished or unknown run id is rejected.
3. Agent principals may only publish advisory typed outputs — never the operational
   records the ORB worker consumes (regime, catalysts, ranking, signals, sizing).
4. The operational typed outputs in ``OPERATIONAL_TYPED_OUTPUTS`` (regime, catalysts,
   ranking, premarket scan, event calendar, eligibility, trade signal, position size) may only be written by a
   ``ALT_AGI_DETERMINISTIC_PRODUCERS`` principal — whatever model_id it declares. Any
   other principal (worker, researcher, agent, even admin) gets 403: these records are
   shared with every strategy / consumed by the ORB worker, so they must come from the
   pipeline's identity. Operators correct a bad record by quarantining it.
5. Agent principals never write observations: POST /v1/snapshots returns 403 for
   them (``forbid_agent_principal``). Agent
   inputs are read from snapshots the backend / pipeline recorded.
6. Only agent principals may cite an alt-agi agent run id (``agr_…`` or the currently
   active run) as producer_run_id — another principal cannot borrow the agent's run.
7. Evidence grounding (``grounding_errors``): agent-principal writes cite evidence only
   by the server-minted ids of their run's evidence ledger (agent_tier/evidence/).
   Unknown ids, ids from another run, claims (observations / disagreements /
   hypotheses) with empty grounded_in, evidence entries that differ from the ledger
   rendering, and reviewed_record_ids that exist in neither intelligence nor snapshots
   are rejected with 422.

The "deterministic" claim itself is restricted to DETERMINISTIC_PRODUCERS in
alt_agi/services/intelligence.py.

Run principals (spec 0009): a chief principal (``ALT_AGI_CHIEF_PRINCIPALS``) writing inside the
office run it began is held to rules 1, 2, 3, 6 and 7 exactly as an agent principal: it must cite
its own active office run (any other run → 422), publishes advisory typed outputs only and is
grounded in that run's ledger. Its findings are never extracted (agent principals only).

``alt_agi.api.provenance`` re-exports this module (back-compat).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from alt_agi.contracts.core import SourceType
from alt_agi.config import settings
from alt_agi.config.roles import ANONYMOUS_TEST_PRINCIPAL, Role, role_registry
from alt_agi.contracts.errors import AgentWriteForbidden, Forbidden
from alt_agi.contracts import registry as _registry
from alt_agi.services.agent_runs import OPERATOR_COPILOT_SKILL, active_run_by_id, current_run
import contextlib

# Both sets are derived from the typed-output registry (alt_agi/contracts/registry.py):
# ADVISORY_TYPED_OUTPUTS — the only typed outputs an agent principal may publish;
# OPERATIONAL_TYPED_OUTPUTS — shared market-wide or consumed by the ORB worker, writable
# only by DETERMINISTIC_PRODUCERS principals (rule 4).
ADVISORY_TYPED_OUTPUTS = _registry.ADVISORY_TYPED_OUTPUTS
OPERATIONAL_TYPED_OUTPUTS = _registry.OPERATIONAL_TYPED_OUTPUTS
# Operational records + the persona checks: DETERMINISTIC_PRODUCERS only.
DETERMINISTIC_ONLY_TYPED_OUTPUTS = _registry.DETERMINISTIC_ONLY_TYPED_OUTPUTS

AGENT_RUN_ID_PREFIX = "agr_"


def deterministic_producers() -> set[str]:
    return set(role_registry().names(Role.DETERMINISTIC_PRODUCER))


def is_deterministic_producer(name: str | None) -> bool:
    return bool(name) and name in deterministic_producers()


def agent_principals() -> set[str]:
    return set(role_registry().names(Role.AGENT))


def is_agent_principal(name: str | None) -> bool:
    return bool(name) and name in agent_principals()


def is_office_principal(name: str | None) -> bool:
    """A CHIEF_PRINCIPALS name: it writes only inside the office run it began (spec 0009)."""
    return role_registry().has(name, Role.CHIEF)


def is_run_principal(name: str | None) -> bool:
    """A principal whose writes are bound to an alt-agi run: agent or chief principals."""
    return is_agent_principal(name) or is_office_principal(name)


def forbid_agent_principal(principal: Any, what: str) -> None:
    """403 when an agent principal attempts an observation write (rule 5)."""
    name = getattr(principal, "name", None)
    if is_agent_principal(name):
        raise AgentWriteForbidden(
            {
                "error": "AGENT_WRITE_FORBIDDEN",
                "principal": name,
                "detail": f"agent principals may not write {what}; agents publish advisory "
                "intelligence only (via the MCP tools) and read observations recorded "
                "by the backend/pipeline",
            },
        )


def read_only_run_error(
    run_ref: str | None, *, typed_output_type: str | None = None, analysis_kind: str | None = None
) -> str | None:
    """A read-only agent run (operator-copilot) may write exactly one thing: its
    AdvisoryAnalysis COPILOT_ANSWER. Any other write citing it is refused server-side
    (not left to the prompt or to verification after the record exists)."""
    ref = (run_ref or "").strip()
    run = active_run_by_id(ref)
    if run is None or run.skill != OPERATOR_COPILOT_SKILL:
        return None
    if typed_output_type == "AdvisoryAnalysis" and analysis_kind == "COPILOT_ANSWER":
        return None
    return f"run {ref!r} is a read-only operator-copilot run: it may only publish its AdvisoryAnalysis COPILOT_ANSWER"


async def provenance_errors(
    *,
    producer: str | None,
    model_id: str | None,
    producer_run_id: str | None,
    typed_output_type: str | None = None,
    analysis_kind: str | None = None,
) -> list[str]:
    errors: list[str] = []
    model = model_id or "deterministic"
    run_ref = (producer_run_id or "").strip()
    agent = is_run_principal(producer)

    if (model != "deterministic" or agent) and not run_ref:
        errors.append(
            f"producer_run_id is required for non-deterministic producers (model_id={model!r}, principal={producer!r})"
        )
    if run_ref and not agent and _cites_agent_run(run_ref):
        errors.append(
            f"producer_run_id {run_ref!r} is an alt-agi agent run; only agent principals "
            f"{sorted(agent_principals())} (or a chief principal, its own office run) may cite it "
            f"(principal={producer!r})"
        )
    if agent:
        errors += await _agent_write_errors(producer, run_ref, typed_output_type)
    ro = read_only_run_error(run_ref, typed_output_type=typed_output_type, analysis_kind=analysis_kind)
    if ro:
        errors.append(ro)
    return errors


async def _agent_write_errors(producer: str | None, run_ref: str, typed_output_type: str | None) -> list[str]:
    """Rules 2 and 3 for a run principal (agent or chief): advisory typed outputs only, its own
    active run (a chief principal: only the office run it began)."""
    errors: list[str] = []
    if typed_output_type is not None and typed_output_type not in ADVISORY_TYPED_OUTPUTS:
        errors.append(
            f"agent principal {producer!r} may only publish advisory typed outputs "
            f"{sorted(ADVISORY_TYPED_OUTPUTS)}; got {typed_output_type!r}"
        )
    if run_ref and not await _run_is_active(run_ref):
        errors.append(f"producer_run_id {run_ref!r} is not an active alt-agi agent run")
    elif run_ref and _cites_other_slot(producer, run_ref):
        errors.append(
            f"producer_run_id {run_ref!r} is another agent principal's active run (chat runs, office runs and "
            f"scheduled/harness runs have separate run slots); principal={producer!r}"
        )
    return errors


def _cites_other_slot(producer: str | None, run_ref: str) -> bool:
    """True when ``run_ref`` is an active run of another slot than ``producer``'s own run (a chat
    principal citing the main run, an agent principal citing the chat or office run, a chief
    principal citing any run but the office run it began)."""
    cited = active_run_by_id(run_ref)
    own = current_run(producer)
    return cited is not None and (own is None or own.run_id != cited.run_id)


GroundingCheck = Callable[[str, dict[str, Any], str], Awaitable[list[str]]]
GROUNDING_UNAVAILABLE = "evidence grounding is not available on this write path; agent writes are refused"


async def grounding_errors(
    *,
    producer: str | None,
    producer_run_id: str | None,
    kind: str,
    body: dict[str, Any],
    check: GroundingCheck | None = None,
) -> list[str]:
    """Rule 7 — only for agent principals with a run reference (rule 2 covers the rest).

    ``check`` is the agent tier's ledger check (``agent_tier.evidence.check_write``),
    injected by the interface layer so this service does not import the agent tier. A
    write path without it refuses agent writes (fail closed)."""
    run_ref = (producer_run_id or "").strip()
    if not is_run_principal(producer) or not run_ref:
        return []
    if check is None:
        return [GROUNDING_UNAVAILABLE]
    return await check(kind, body, run_ref)


def _cites_agent_run(run_ref: str) -> bool:
    """True when run_ref is an agent run id (minted ``agr_…``) or the active run."""
    if run_ref.startswith(AGENT_RUN_ID_PREFIX):
        return True
    try:
        return active_run_by_id(run_ref) is not None
    except Exception:
        return False


async def _run_is_active(run_id: str) -> bool:
    from alt_agi.storage.agent_runs import AgentRunRepo  # noqa: PLC0415
    from alt_agi.storage.duckdb_database import get_duck  # noqa: PLC0415

    try:
        return await AgentRunRepo(get_duck()).is_active(run_id)
    except Exception:
        return False


def body_model_id(body: dict[str, Any]) -> str:
    return body.get("model_id") or "deterministic"


# ── CANDIDATES snapshot producers (defense in depth for the ranking pipeline) ──


def pipeline_principal_name() -> str:
    """Name of the principal the in-process pipeline authenticates as ("pipeline" when no
    token is configured/resolvable). In-process imports stamp snapshots with it."""
    from alt_agi.services.principals import TokenConfigError, authenticate  # noqa: PLC0415

    token = settings.pipeline_token
    try:
        principal = authenticate(token) if token else None
    except TokenConfigError:
        principal = None
    return principal.name if principal is not None else "pipeline"


def candidate_snapshot_producers() -> set[str]:
    """Principals whose CANDIDATES snapshots the pipeline may rank: CANDIDATE_SNAPSHOT_PRODUCERS
    + the pipeline principal + configured admin principals — never a role or agent principal.

    Like trade_snapshot_producers, the auth-skipped test principal counts only when auth is
    off, and the legacy single-token principal only when ALT_AGI_API_TOKEN is set."""
    from alt_agi.services.principals import TokenConfigError, configured_tokens, role_principal_names  # noqa: PLC0415

    names = set(role_registry().names(Role.CANDIDATE_SNAPSHOT_PRODUCER)) | {pipeline_principal_name()}
    with contextlib.suppress(TokenConfigError):
        names |= {e.name for e in configured_tokens() if "admin" in e.scopes}
    return names - set(role_principal_names()) - agent_principals()


def candidate_snapshot_trusted(snapshot: dict[str, Any], *, producers: set[str], legacy_cutoff: str | None) -> bool:
    """True when the pipeline may rank this CANDIDATES snapshot.

    ``produced_by`` must be one of ``producers``; a NULL ``produced_by`` (row written
    before migration 17) is accepted only when it was recorded before ``legacy_cutoff``
    (the ISO instant the column appeared)."""
    from datetime import datetime  # noqa: PLC0415

    produced_by = snapshot.get("produced_by")
    if produced_by:
        return produced_by in producers
    if not legacy_cutoff:
        return False
    try:
        recorded = snapshot.get("recorded_at")
        recorded_dt = (
            recorded if isinstance(recorded, datetime) else datetime.fromisoformat(str(recorded).replace("Z", "+00:00"))
        )
        return recorded_dt < datetime.fromisoformat(legacy_cutoff)
    except (TypeError, ValueError):
        return False


# ── Account-evidence snapshot producers (lever / intelligence-gate value, debrief import) ──

# Snapshots the lever registry, the intelligence-gate value check and the debrief import
# count as account evidence. Each must be account-sourced (never PUBLIC_OBSERVATION,
# which every isolation clause admits) and come from a trusted producer.
TRADE_EVIDENCE_SNAPSHOT_TYPES = frozenset({"TRADE_OUTCOME", "DECISION", "SIGNALS"})
# Post-close import inputs: deduped by (type, session_id), so a planted row must not
# count as "already imported".
IMPORT_EVIDENCE_SNAPSHOT_TYPES = frozenset({"EXECUTIONS", "PERFORMANCE"})
ACCOUNT_SOURCE_TYPES: tuple[str, ...] = (SourceType.PAPER_ACTUAL.value, SourceType.LIVE_ACTUAL.value)
SKIP_REPLAY_SNAPSHOT_TYPE = "SKIP_REPLAY"
SKIP_REPLAY_SOURCE_TYPES: tuple[str, ...] = (SourceType.SHADOW_SIMULATION.value,)


def trade_snapshot_producers() -> set[str]:
    """Principals whose TRADE_OUTCOME / DECISION / SIGNALS (and post-close EXECUTIONS /
    PERFORMANCE) snapshots count: TRADE_SNAPSHOT_PRODUCERS + the pipeline principal (backend
    import) + configured admin principals — never a role or agent principal.

    Like skip_replay_producers, the auth-skipped test principal counts only when auth is
    off, and the legacy single-token principal only when ALT_AGI_API_TOKEN is set — even
    if either is listed in TRADE_SNAPSHOT_PRODUCERS."""
    from alt_agi.services.principals import TokenConfigError, configured_tokens, role_principal_names  # noqa: PLC0415

    names = set(role_registry().names(Role.TRADE_SNAPSHOT_PRODUCER)) | {pipeline_principal_name()}
    with contextlib.suppress(TokenConfigError):
        names |= {e.name for e in configured_tokens() if "admin" in e.scopes}
    return names - set(role_principal_names()) - agent_principals()


def skip_replay_producers() -> set[str]:
    """Principals whose SKIP_REPLAY snapshots count: EXPERIMENT_RUNNER_PRINCIPALS only
    (plus the auth-skipped test principal when auth is off)."""
    names = set(role_registry().names(Role.EXPERIMENT_RUNNER)) - agent_principals()
    if not settings.require_auth:
        names.add(ANONYMOUS_TEST_PRINCIPAL)
    return names


def evidence_rule(snapshot_type: str | None) -> tuple[tuple[str, ...], set[str]] | None:
    """(allowed source types, trusted producers) for a guarded snapshot type, else None."""
    if snapshot_type in TRADE_EVIDENCE_SNAPSHOT_TYPES or snapshot_type in IMPORT_EVIDENCE_SNAPSHOT_TYPES:
        return ACCOUNT_SOURCE_TYPES, trade_snapshot_producers()
    if snapshot_type == SKIP_REPLAY_SNAPSHOT_TYPE:
        return SKIP_REPLAY_SOURCE_TYPES, skip_replay_producers()
    return None


def evidence_source_error(snapshot_type: str | None, source_type: str | None) -> str | None:
    """422 text when a TRADE_OUTCOME / DECISION / SIGNALS / SKIP_REPLAY snapshot carries a
    source type the value checks must not count (e.g. PUBLIC_OBSERVATION)."""
    if snapshot_type in TRADE_EVIDENCE_SNAPSHOT_TYPES:
        allowed = ACCOUNT_SOURCE_TYPES
    elif snapshot_type == SKIP_REPLAY_SNAPSHOT_TYPE:
        allowed = SKIP_REPLAY_SOURCE_TYPES
    else:
        return None
    if source_type in allowed:
        return None
    return f"context.source_type for {snapshot_type} snapshots must be one of {list(allowed)}, got {source_type!r}"


def forbid_untrusted_evidence_producer(principal: Any, snapshot_type: str | None) -> None:
    """403 UNTRUSTED_SNAPSHOT_PRODUCER when ``principal`` may not write this account-evidence
    snapshot type (TRADE_OUTCOME / DECISION / SIGNALS / SKIP_REPLAY)."""
    if snapshot_type not in TRADE_EVIDENCE_SNAPSHOT_TYPES and snapshot_type != SKIP_REPLAY_SNAPSHOT_TYPE:
        return
    rule = evidence_rule(snapshot_type)
    name = getattr(principal, "name", None)
    if rule is None or (name and name in rule[1]):
        return
    setting = (
        "EXPERIMENT_RUNNER_PRINCIPALS" if snapshot_type == SKIP_REPLAY_SNAPSHOT_TYPE else "TRADE_SNAPSHOT_PRODUCERS"
    )
    raise Forbidden(
        detail={
            "error": "UNTRUSTED_SNAPSHOT_PRODUCER",
            "principal": name,
            "snapshot_type": snapshot_type,
            "detail": f"{snapshot_type} snapshots are counted by the lever / gate value checks and "
            f"are accepted only from ALT_AGI_{setting} (or the pipeline / admin principals)",
        },
    )


def trusted_evidence_sql(snapshot_type: str, alias: str = "") -> tuple[str, list[Any]]:
    """SQL predicate (`` AND ...``) restricting a guarded snapshot type to its allowed source
    types and trusted producers. ``produced_by IS NULL`` rows are accepted: every API write
    path stamps produced_by, so NULL means an in-process writer or a pre-migration-17 row."""
    rule = evidence_rule(snapshot_type)
    if rule is None:
        return "", []
    sources, producers = rule
    a = f"{alias}." if alias else ""
    names = sorted(producers)
    trusted = f"{a}produced_by IN ({','.join('?' * len(names))})" if names else "FALSE"
    sql = f" AND {a}source_type IN ({','.join('?' * len(sources))}) AND ({a}produced_by IS NULL OR {trusted})"
    return sql, [*sources, *names]
