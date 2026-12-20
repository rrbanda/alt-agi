"""``publish_intelligence`` — the POST /v1/intelligence use case (steps 2-7 of the
package docstring; step 1 is ``validation.validate_record``)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from alt_agi.contracts.core import MARKET_WIDE_STRATEGY_ID, SourceType
from alt_agi.contracts.errors import Forbidden, ServiceUnavailable, ValidationFailed
from alt_agi.services.intelligence.validation import validate_record
from alt_agi.services.principals import LEGACY_PRINCIPAL, enforce_record_access
from alt_agi.services.provenance import (
    DETERMINISTIC_ONLY_TYPED_OUTPUTS,
    GroundingCheck,
    deterministic_producers,
    grounding_errors,
    provenance_errors,
)
from alt_agi.storage.digests import intelligence_digest
from alt_agi.storage.repos.intelligence import intelligence_conflict
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import (
    MARKET_WIDE_TYPED_OUTPUT_TYPES,
    IntelligenceRepo,
    SnapshotRepo,
    is_market_wide,
)

logger = logging.getLogger("alt_agi.api.intelligence")

AdvisoryHook = Callable[[dict[str, Any], str], Awaitable[None]]


@dataclass(frozen=True)
class PublishIntelligence:
    """Command: publish one intelligence record as ``principal``.

    ``body`` is the client JSON (validated here, not by FastAPI, so the OpenAPI schema and
    the 422 bodies stay exactly as they were). ``on_advisory`` runs after an agent's
    AdvisoryAnalysis is stored (agent findings extraction) and ``grounding`` is the
    agent tier's evidence-ledger check — both injected by the interface so services do
    not import the agent tier."""

    body: dict[str, Any]
    principal: Any
    on_advisory: AdvisoryHook | None = field(default=None, compare=False)
    grounding: GroundingCheck | None = field(default=None, compare=False)


@dataclass(frozen=True)
class PublishOutcome:
    created: bool
    intelligence_id: str
    record: dict[str, Any] | None = None

    def as_response(self) -> dict[str, Any]:
        if self.created:
            return {"created": True, "intelligence_id": self.intelligence_id}
        return {"created": False, "intelligence_id": self.intelligence_id, "record": self.record}


@dataclass(frozen=True)
class Producer:
    """The authenticated writer — provenance is server-assigned, never from the body."""

    name: str
    is_admin: bool
    deterministic: set[str]

    @classmethod
    def of(cls, principal: Any) -> Producer:
        return cls(
            name=getattr(principal, "name", None) or "unknown",
            is_admin=bool(principal is not None and principal.has("admin")),
            deterministic=deterministic_producers(),
        )

    @property
    def is_deterministic(self) -> bool:
        return self.name in self.deterministic


def stamp_market_wide(body: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """(body, market_wide). Market-wide public records (regime, premarket scan, ...) are
    strategy-neutral: one record per session shared by every strategy, so they carry the
    reserved strategy_id whatever the producer sent. Only those may carry it (422)."""
    body_ctx = body.get("context") or {}
    market_wide = is_market_wide(body_ctx.get("source_type"), body.get("typed_output_type"))
    if market_wide and body_ctx.get("strategy_id") != MARKET_WIDE_STRATEGY_ID:
        return {**body, "context": {**body_ctx, "strategy_id": MARKET_WIDE_STRATEGY_ID}}, True
    if not market_wide and body_ctx.get("strategy_id") == MARKET_WIDE_STRATEGY_ID:
        raise ValidationFailed(
            detail={
                "errors": [
                    f"strategy_id {MARKET_WIDE_STRATEGY_ID!r} is reserved for PUBLIC_OBSERVATION "
                    f"records of {sorted(MARKET_WIDE_TYPED_OUTPUT_TYPES)}; got "
                    f"typed_output_type={body.get('typed_output_type')!r} "
                    f"source_type={body_ctx.get('source_type')!r}"
                ]
            },
        )
    return body, market_wide


async def _strategy_scope_errors(repo: SnapshotRepo, snap_ids: list[str], strategy_id: str) -> list[str]:
    errors = []
    for sid in snap_ids:
        try:
            snap = await repo.get_by_id(sid)
        except Exception as exc:
            raise ServiceUnavailable(detail=f"Database error reading snapshot {sid!r}: {exc}") from exc
        if not snap:
            continue
        snap_strat = snap.get("context", {}).get("strategy_id", "")
        if snap_strat and snap_strat != strategy_id:
            errors.append(
                f"Snapshot {sid!r} strategy_id {snap_strat!r} does not match intelligence strategy_id {strategy_id!r}"
            )
    return errors


async def check_input_snapshots(snap_ids: list[str], strategy_id: str, market_wide: bool) -> None:
    """Referenced snapshots must exist, belong to the record's strategy (unless the record
    is market-wide) and not be quarantined (422)."""
    repo = SnapshotRepo(get_duck())
    missing = await repo.verify_ids_exist(snap_ids)
    if missing:
        raise ValidationFailed(detail={"errors": [f"Unknown snapshot IDs: {missing}"]})
    if strategy_id and not market_wide:
        scope_errors = await _strategy_scope_errors(repo, snap_ids, strategy_id)
        if scope_errors:
            raise ValidationFailed(detail={"errors": scope_errors})
    source_types = await repo.get_source_types(snap_ids)
    quarantined = [sid for sid in snap_ids if source_types.get(sid) == SourceType.QUARANTINED_FIXTURE.value]
    if quarantined:
        raise ValidationFailed(detail={"errors": [f"input_snapshot_ids cite quarantined snapshots: {quarantined}"]})


def check_deterministic_claim(producer: Producer, body: dict[str, Any]) -> str:
    """The claimed model_id; only DETERMINISTIC_PRODUCERS may claim "deterministic" (403)."""
    claimed_model = body.get("model_id", "deterministic") or "deterministic"
    if claimed_model == "deterministic" and not producer.is_deterministic:
        raise Forbidden(
            detail=(
                f"principal {producer.name!r} may not publish model_id='deterministic' "
                f"(reserved for: {sorted(producer.deterministic)})"
            ),
        )
    return claimed_model


async def check_provenance(
    producer: Producer, body: dict[str, Any], claimed_model: str, grounding: GroundingCheck | None = None
) -> None:
    """Provenance rules then evidence grounding (422, api/provenance rules 1-3, 6-7)."""
    typed = typed_raw if isinstance(typed_raw := body.get("typed_output"), dict) else {}
    errors = await provenance_errors(
        producer=producer.name,
        model_id=claimed_model,
        producer_run_id=body.get("producer_run_id"),
        typed_output_type=body.get("typed_output_type", ""),
        analysis_kind=typed.get("analysis_kind"),
    )
    if not errors:
        errors = await grounding_errors(
            producer=producer.name,
            producer_run_id=body.get("producer_run_id"),
            kind="intelligence",
            body=body,
            check=grounding,
        )
    if errors:
        raise ValidationFailed(detail={"errors": errors})


def check_operational_writer(producer: Producer, body: dict[str, Any]) -> None:
    """Operational records (shared market-wide / consumed by the ORB worker) and the persona
    checks come only from the deterministic producers' identity, whatever model_id they declare (403)."""
    tot = body.get("typed_output_type", "")
    if tot in DETERMINISTIC_ONLY_TYPED_OUTPUTS and not producer.is_deterministic:
        raise Forbidden(
            detail=(
                f"principal {producer.name!r} may not publish operational typed output {tot!r} "
                f"(reserved for: {sorted(producer.deterministic)})"
            ),
        )


def intelligence_row(body: dict[str, Any], snap_ids: Any, producer: str) -> dict[str, Any]:
    """The flat repository row for a validated, stamped body."""
    context = body.get("context", {})
    row = {
        "intelligence_id": body["intelligence_id"],
        "producer_run_id": body.get("producer_run_id", ""),
        "skill_name": body["skill_name"],
        "skill_version": body.get("skill_version", ""),
        "model_id": body.get("model_id", "deterministic"),
    }
    for f in ("installation_id", "environment", "account_ref", "strategy_id", "strategy_version", "config_digest"):
        row[f] = context.get(f, "")
    row.update(
        session_id=context.get("session_id"),
        session_date=context.get("session_date"),
        data_feed=context.get("data_feed", ""),
        source_type=context.get("source_type", ""),
        input_snapshot_ids=snap_ids,
        as_of=body["as_of"],
        valid_until=body["valid_until"],
        status=body["status"],
        evidence=body.get("evidence", []),
        findings=body.get("findings", []),
        metrics=body.get("metrics", {}),
        typed_output=body.get("typed_output"),
        typed_output_type=body.get("typed_output_type", ""),
        summary=body.get("summary", ""),
        limitations=body.get("limitations", []),
        supersedes_id=body.get("supersedes_id"),
        produced_by=producer,
    )
    return row


def may_supersede(producer: str, owner: str | None, is_admin: bool, deterministic: set[str]) -> bool:
    """Supersession ownership rule.

    - A principal may supersede its own records; admin may supersede anything.
    - A DETERMINISTIC_PRODUCERS principal may also supersede records with no recorded
      owner (pre-provenance rows), the legacy shared token's records, and other
      deterministic producers' records — so the scoped ``pipeline`` token can refresh
      what the legacy token (or a previous pipeline identity) wrote on deploy day.
    - Nobody else may hide another principal's record (an agent can never supersede
      the deterministic decision of record).
    """
    if is_admin or owner == producer:
        return True
    if producer in deterministic:
        return not owner or owner == LEGACY_PRINCIPAL or owner in deterministic
    return False


def _supersession_scope_errors(supersedes_id: str, target: dict[str, Any], body: dict[str, Any]) -> list[str]:
    context = body.get("context", {})
    errors = []
    for fld, mine in (
        ("strategy_id", context.get("strategy_id", "")),
        ("environment", context.get("environment", "")),
        ("skill_name", body["skill_name"]),
    ):
        if target[fld] != mine:
            errors.append(
                f"supersedes_id {supersedes_id!r} has {fld}={target[fld]!r}; "
                f"a record may only supersede one with the same {fld} ({mine!r})"
            )
    return errors


async def check_supersession(repo: IntelligenceRepo, body: dict[str, Any], producer: Producer) -> None:
    """Supersession stays within one scope (strategy, environment, skill) and respects
    ownership (``may_supersede``) — 422."""
    supersedes_id = body.get("supersedes_id")
    if not supersedes_id:
        return
    if supersedes_id == body["intelligence_id"]:
        raise ValidationFailed(detail={"errors": ["supersedes_id cannot reference the record itself"]})
    target = await repo.get_scope(supersedes_id)
    if target is None:
        raise ValidationFailed(detail={"errors": [f"supersedes_id {supersedes_id!r} does not exist"]})
    errors = _supersession_scope_errors(supersedes_id, target, body)
    owner = target.get("produced_by")
    if not may_supersede(producer.name, owner, producer.is_admin, producer.deterministic):
        errors.append(
            f"supersedes_id {supersedes_id!r} was produced by {owner!r}; "
            f"principal {producer.name!r} may only supersede its own records"
        )
    if errors:
        raise ValidationFailed(detail={"errors": errors})


def publish_events(body: dict[str, Any], market_wide: bool) -> None:
    """SSE events — fire-and-forget, never blocks or rolls back the insert."""
    try:
        from alt_agi import events as _events  # noqa: PLC0415

        ctx = body.get("context") or {}
        # Market-wide records broadcast to every strategy's subscribers (None = all).
        strategy_id = None if market_wide else ctx.get("strategy_id")
        common = {
            "intelligence_id": body["intelligence_id"],
            "skill_name": body["skill_name"],
            "typed_output_type": body.get("typed_output_type", ""),
        }
        scope = {
            "session_date": ctx.get("session_date"),
            # For per-principal environment filtering of the SSE stream
            "source_type": ctx.get("source_type", ""),
            "environment": ctx.get("environment", ""),
        }
        _events.publish_nowait(
            "intelligence_published",
            {
                **common,
                "status": body["status"],
                "model_id": body.get("model_id", ""),
                "summary": body.get("summary", ""),
                **scope,
            },
            strategy_id=strategy_id,
        )
        # Emit a dedicated supersession event so dashboards can track Hermes lag
        if body.get("supersedes_id"):
            _events.publish_nowait(
                "intelligence_superseded",
                {
                    "intelligence_id": body["intelligence_id"],
                    "supersedes_id": body["supersedes_id"],
                    "skill_name": body["skill_name"],
                    "typed_output_type": body.get("typed_output_type", ""),
                    "model_id": body.get("model_id", ""),
                    **scope,
                },
                strategy_id=strategy_id,
            )
    except Exception:
        logger.debug("intelligence event publish failed", exc_info=True)  # never affects the response


async def _authorise(cmd: PublishIntelligence) -> tuple[dict[str, Any], bool, Producer]:
    """Steps 1-5: (stamped body, market_wide, producer) or a domain error."""
    errors = validate_record(cmd.body)
    if errors:
        raise ValidationFailed(detail={"errors": errors})
    body, market_wide = stamp_market_wide(cmd.body)
    ctx = body.get("context") or {}
    # Principals with an environments list may only write records they could read.
    enforce_record_access(cmd.principal, ctx.get("source_type"), ctx.get("environment"))
    snap_ids = body.get("input_snapshot_ids", [])
    if snap_ids:
        await check_input_snapshots(snap_ids, ctx.get("strategy_id", ""), market_wide)
    producer = Producer.of(cmd.principal)
    claimed_model = check_deterministic_claim(producer, body)
    await check_provenance(producer, body, claimed_model, cmd.grounding)
    check_operational_writer(producer, body)
    return body, market_wide, producer


async def _replay_or_check(
    cmd: PublishIntelligence,
) -> tuple[PublishOutcome | None, dict[str, Any], bool, Producer, dict[str, Any], IntelligenceRepo, str | None]:
    """Steps 1-6 (read-only): the idempotent-replay outcome, or None once the record has
    passed every pre-insert rule (with what the insert needs)."""
    body, market_wide, producer = await _authorise(cmd)
    record_id = body["intelligence_id"]
    row = intelligence_row(body, body.get("input_snapshot_ids", []), producer.name)
    repo = IntelligenceRepo(get_duck())

    # Idempotent replay (same id + same content) is answered before the supersession
    # ownership rule: replaying a record that already exists changes nothing.
    stored_digest = await repo.get_content_digest(record_id)
    if stored_digest is not None and stored_digest == intelligence_digest(row):
        return (
            PublishOutcome(False, record_id, await repo.get_by_id(record_id)),
            body,
            market_wide,
            producer,
            row,
            repo,
            stored_digest,
        )

    await check_supersession(repo, body, producer)
    return None, body, market_wide, producer, row, repo, stored_digest


async def preflight_intelligence(cmd: PublishIntelligence) -> PublishOutcome:
    """What ``publish_intelligence`` would do now, without writing anything: the same
    domain errors for every pre-insert rule, 409 when the id exists with other content,
    else the outcome (``created=False`` for an idempotent replay). Used by the pipeline's
    shadow transport to compare the in-process path with an HTTP publish."""
    replay, body, _mw, _producer, _row, _repo, stored_digest = await _replay_or_check(cmd)
    if replay is not None:
        return replay
    if stored_digest is not None:
        raise intelligence_conflict(body["intelligence_id"])
    return PublishOutcome(True, body["intelligence_id"])


async def publish_intelligence(cmd: PublishIntelligence) -> PublishOutcome:
    """POST /v1/intelligence. Raises domain errors (422 / 403 / 409 / 503)."""
    replay, body, market_wide, producer, row, repo, _digest = await _replay_or_check(cmd)
    if replay is not None:
        return replay
    record_id = body["intelligence_id"]
    result = await repo.insert(row)  # ConflictError -> 409 (alt_agi.api.errors)
    if result == "exists":
        return PublishOutcome(False, record_id, await repo.get_by_id(record_id))

    publish_events(body, market_wide)
    # Value measurement: an agent's advisory claims become reviewable agent_findings.
    if cmd.on_advisory and body.get("typed_output_type") == "AdvisoryAnalysis" and body.get("producer_run_id"):
        await cmd.on_advisory(body, producer.name)
    return PublishOutcome(True, record_id)
