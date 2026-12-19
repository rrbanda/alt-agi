"""Agent learning API (docs/concepts/agent-learning.md).

GET  /v1/agent/lessons                    (read)  — governed lessons, newest first; status filter
GET  /v1/agent/lessons/{lesson_id}        (read)  — one lesson with its cited failures + evaluation
POST /v1/agent/lessons/{lesson_id}/retire (admin) — retire a lesson (audited); it is no longer
     delivered. The agent cannot retire or edit lessons — it can only propose them through
     the MCP tool ``propose_lesson``, behind the deterministic gate.

A token with an ``environments`` list sees public-scope lessons and the account-scope
lessons proposed by runs in its environments.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from alt_agi.api.agent_runs import principal_environments
from alt_agi.api.auth import require_token
from alt_agi.config import settings
from alt_agi.services.principals import environment_forbidden
from alt_agi.contracts.errors import NotFound, ValidationFailed
from alt_agi.storage.agent_learning import AgentLearningRepo
from alt_agi.storage.duckdb_database import get_duck

router = APIRouter(prefix="/v1/agent", tags=["agent"])

_STATUSES = ("active", "retired")


class LessonRetire(BaseModel):
    reason: str = Field(min_length=1, max_length=500, description="Why — kept on the lesson and in the audit log")


def _visible(principal: Any, lesson: dict[str, Any]) -> bool:
    allowed = principal_environments(principal)
    return allowed is None or lesson.get("data_scope") == "public" or lesson.get("environment") in allowed


async def _lesson_for(principal: Any, lesson_id: str) -> dict[str, Any]:
    lesson = await AgentLearningRepo(get_duck()).get_lesson(lesson_id)
    if lesson is None:
        raise NotFound(detail=f"lesson {lesson_id!r} not found")
    if not _visible(principal, lesson):
        raise environment_forbidden(principal, f"lesson {lesson_id} (environment {lesson.get('environment')})")
    return lesson


@router.get("/lessons")
async def list_lessons(
    status: str | None = Query(None, description="active | retired"),
    limit: int = Query(100, ge=1, le=500),
    principal=Depends(require_token),
) -> dict:
    """Governed agent lessons visible to the caller, newest first, plus the gate settings."""
    if status and status not in _STATUSES:
        raise ValidationFailed(detail=f"status must be one of {list(_STATUSES)}")
    repo = AgentLearningRepo(get_duck())
    items = await repo.list_lessons(status=status, environments=principal_environments(principal), limit=limit)
    return {
        "items": items,
        "count": len(items),
        "enabled": settings.AGENT_LESSONS_ENABLED,
        "max_active": settings.AGENT_LESSONS_MAX_ACTIVE,
        "max_per_run": settings.AGENT_LESSONS_MAX_PER_RUN,
        "max_chars": settings.AGENT_LESSONS_MAX_CHARS,
        "eval_deliveries": settings.AGENT_LESSONS_EVAL_DELIVERIES,
    }


@router.get("/lessons/{lesson_id}")
async def get_lesson(lesson_id: str, principal=Depends(require_token)) -> dict:
    return await _lesson_for(principal, lesson_id)


@router.post("/lessons/{lesson_id}/retire")
async def retire_lesson(lesson_id: str, body: LessonRetire, principal=Depends(require_token)) -> dict:
    """Admin: retire a lesson (idempotent; a retired lesson is returned unchanged)."""
    await _lesson_for(principal, lesson_id)
    by = str(getattr(principal, "name", None) or "admin")
    retired = await AgentLearningRepo(get_duck()).retire(lesson_id, by=by, reason=f"admin: {body.reason}")
    if retired is None:  # deleted between the read and the update (never purged, so not expected)
        raise NotFound(detail=f"lesson {lesson_id!r} not found")
    return retired
