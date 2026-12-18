"""Extractor provenance use case: record one extractor run (``POST /v1/extractors/runs``).

Shared by the HTTP router and the pipeline's in-process run recorder.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from alt_agi.contracts.errors import ValidationFailed
from alt_agi.services.provenance import forbid_agent_principal
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.extractor_runs import ExtractorRunRepo

_SHA_PATTERN = r"^[0-9a-f]{64}$"


class ExtractorRunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=4, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")
    task: str = Field(min_length=1, max_length=64)
    task_version: str = Field(min_length=1, max_length=32)
    prompt_sha256: str = Field(pattern=_SHA_PATTERN)
    model: str = Field(min_length=1, max_length=200)
    provider: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)
    input_digest: str = Field(pattern=_SHA_PATTERN)
    input: dict[str, Any]
    raw_response: str | None = Field(default=None, max_length=65536)
    parsed: dict[str, Any] | None = None
    valid: bool
    error: str | None = Field(default=None, max_length=4000)
    latency_ms: int | None = Field(default=None, ge=0)
    intelligence_id: str | None = Field(default=None, max_length=200)


async def record_run(body: ExtractorRunIn, principal: Any) -> dict[str, Any]:
    """Agents 403; inconsistent valid/parsed/error 422; ExtractorRunConflict 409."""
    forbid_agent_principal(principal, "extractor runs")
    row = body.model_dump()
    if body.valid and body.parsed is None:
        raise ValidationFailed(detail="valid runs must include parsed output")
    if not body.valid and not body.error:
        raise ValidationFailed(detail="invalid runs must include an error")
    result = await ExtractorRunRepo(get_duck()).insert(row)  # ExtractorRunConflict -> 409 (alt_agi.api.errors)
    return {"run_id": body.run_id, "created": result == "created"}
