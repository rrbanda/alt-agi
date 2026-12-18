"""Shared helpers for the deterministic skills: ids, time, supersession and publishing."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import httpx

if TYPE_CHECKING:
    from alt_agi.pipeline.deterministic import DeterministicSkillRunner

# One logger for every skill (the historical name, so log routing/filters are unchanged).
logger = logging.getLogger("alt_agi.pipeline.deterministic")

SESSION_DATE_FMT = "%Y-%m-%d"
ET_TZ = ZoneInfo("America/New_York")
HTTP_CONFLICT = 409


class PipelineDeadlineExceeded(TimeoutError):
    """Raised instead of publishing once the pipeline circuit breaker has tripped."""


def isoformat(dt: datetime) -> str:
    return dt.isoformat()


def intel_id(skill: str, session_date: str, suffix: str = "") -> str:
    base = f"{skill}-{session_date}"
    if suffix:
        base = f"{base}-{suffix}"
    return base


def strategy_tag(strategy_id: str | None) -> str:
    """Id-safe strategy component for strategy-scoped intelligence ids."""
    tag = re.sub(r"[^a-z0-9]+", "-", (strategy_id or "").lower()).strip("-")
    return tag or "nostrategy"


def typed_output(rec: dict[str, Any] | None) -> dict[str, Any]:
    """A record's typed_output as a dict (tolerates a JSON string; {} when unparseable)."""
    to = (rec or {}).get("typed_output") or {}
    if isinstance(to, str):
        try:
            to = json.loads(to)
        except Exception:
            to = {}
    return to


def producer_run_id(session_date: str) -> str:
    return f"pipeline-runner-{session_date}"


def session_valid_until(session_date: str, now: datetime, hours: float = 10) -> str:
    """16:30 ET on the session date, or ``now + hours`` once that has passed."""
    sess = datetime.strptime(session_date, SESSION_DATE_FMT)
    eod = sess.replace(hour=16, minute=30, tzinfo=ET_TZ).astimezone(UTC)
    return isoformat(eod if eod > now else now + timedelta(hours=hours))


def session_valid_until_or_fallback(session_date: str, now: datetime, hours: float) -> str:
    """``session_valid_until`` that never raises (``now + hours`` on a bad date)."""
    try:
        return session_valid_until(session_date, now, hours)
    except Exception:
        return isoformat(now + timedelta(hours=hours))


def supersedable(prev: dict[str, Any], ctx: dict[str, Any], skill_name: str) -> bool:
    """alt-agi only accepts supersession within one (strategy, environment, skill)
    scope. PUBLIC_OBSERVATION reads span environments, so check before linking."""
    pctx = prev.get("context") or {}
    ok = (
        prev.get("skill_name") == skill_name
        and pctx.get("strategy_id") == ctx.get("strategy_id")
        and pctx.get("environment") == ctx.get("environment")
    )
    if not ok:
        logger.info(
            "pipeline: not superseding %s — different scope (skill=%s env=%s strategy=%s)",
            prev.get("intelligence_id"),
            prev.get("skill_name"),
            pctx.get("environment"),
            pctx.get("strategy_id"),
        )
    return ok


def ranking_matches(rec: dict[str, Any], snap_id: str, content_digest: str) -> bool:
    """A deterministic v2 CandidateRanking of this CANDIDATES snapshot."""
    to = rec.get("typed_output") or {}
    if isinstance(to, str):
        try:
            to = json.loads(to)
        except ValueError:
            return False
    if to.get("ranking_method_id") != "deterministic-weighted-v2":
        return False
    if snap_id and to.get("candidate_snapshot_id") == snap_id:
        return True
    return bool(content_digest) and to.get("candidate_content_digest") == content_digest


def stored(rt: DeterministicSkillRunner, post_result: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """Return the published record itself (with typed_output), not the POST ack.

    Downstream skills (opportunity-ranking) read regime/catalyst typed_output; the
    POST response only carries {created, intelligence_id}. Falls back to the record
    we just sent if the read-back fails. Keeps "created" for callers/logging.
    """
    rid = post_result.get("intelligence_id") or record.get("intelligence_id")
    out: dict[str, Any] = record
    try:
        fetched = rt._get(f"/v1/intelligence/{rid}")
        if isinstance(fetched, dict) and fetched.get("typed_output") is not None:
            out = fetched
    except Exception as exc:
        logger.debug("pipeline: read-back of %s failed, using sent record: %s", rid, exc)
    return {**out, "created": post_result.get("created", True)}


def _same_scope(prev: dict[str, Any], record: dict[str, Any]) -> bool:
    pctx, rctx = prev.get("context") or {}, record.get("context") or {}
    return (
        prev.get("skill_name") == record.get("skill_name")
        and pctx.get("strategy_id") == rctx.get("strategy_id")
        and pctx.get("environment") == rctx.get("environment")
    )


def publish_fixed_id(rt: DeterministicSkillRunner, record: dict[str, Any]) -> dict[str, Any]:
    """POST a record whose intelligence_id is fixed per session (regime, catalysts).

    The idempotency read uses exclude_expired, so once the session's record has
    expired (4h) a re-run misses it and its POST with the same id conflicts (409).
    On 409 the record is re-published under ``<id>-r<unix_ts>``, superseding the
    existing (expired) record when it is in the same (strategy, environment, skill)
    scope — the same pattern as the event-calendar / premarket-scan refresh.
    """
    try:
        return rt._post("/v1/intelligence", record)
    except httpx.HTTPStatusError as exc:
        if exc.response is None or exc.response.status_code != HTTP_CONFLICT:
            raise
    base_id = record["intelligence_id"]
    supersedes = record.get("supersedes_id")
    try:
        prev = None if supersedes else rt._get(f"/v1/intelligence/{base_id}")
    except Exception:
        prev = None
    # An explicit supersedes_id (the latest visible record, e.g. a non-COMPLETE regime
    # being retried) wins; otherwise link to the conflicting fixed-id record.
    if isinstance(prev, dict) and _same_scope(prev, record):
        supersedes = base_id
    fresh = {**record, "intelligence_id": f"{base_id}-r{int(rt.now().timestamp())}", "supersedes_id": supersedes}
    logger.info(
        "pipeline: %s exists with different content (expired) — publishing %s superseding %s",
        base_id,
        fresh["intelligence_id"],
        supersedes,
    )
    return rt._post("/v1/intelligence", fresh)


def latest_public(rt: DeterministicSkillRunner, typed_output_type: str) -> dict[str, Any] | None:
    """The session's latest unexpired record of ``typed_output_type`` in the runner's scope."""
    items = (
        rt._get(
            "/v1/intelligence",
            params={
                "typed_output_type": typed_output_type,
                "strategy_id": rt._ctx.get("strategy_id", ""),
                "session_date": rt._session_date,
                "exclude_expired": "true",
                "limit": "1",
            },
        ).get("items")
        or []
    )
    return items[0] if items else None


def source_evidence(
    session_date: str, skill: str, sources: list[dict[str, Any]], as_of: datetime
) -> list[dict[str, Any]]:
    """One evidence entry per available source (deduplicated by slug)."""
    evidence, seen = [], set()
    for src in sources:
        if not src.get("available") or not src.get("retrieved_at"):
            continue
        slug = re.sub(r"[^a-z0-9]+", "-", src["name"].lower()).strip("-")[:48]
        eid = f"ev-{skill}-{session_date}-{slug}"
        if eid in seen:
            continue
        seen.add(eid)
        observed = min(datetime.fromisoformat(src["retrieved_at"]), as_of)
        evidence.append(
            {
                "evidence_id": eid,
                "source": src["name"],
                "source_reference": src.get("url") or "computed",
                "observed_at": isoformat(observed),
                "available_at": isoformat(observed),
                "description": f"{src['name']} read at {src['retrieved_at']}",
            }
        )
    return evidence
