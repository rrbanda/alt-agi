"""Domain exceptions map to exactly the response an equivalent HTTPException gives."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from alt_agi.api.errors import register_exception_handlers
from alt_agi.contracts.errors import (
    AgentWriteForbidden,
    Conflict,
    DomainError,
    EnvironmentForbidden,
    Forbidden,
    NotFound,
    RateLimited,
    ServiceUnavailable,
    ValidationFailed,
)
from alt_agi.extractors.store import ExtractorRunConflict
from alt_agi.storage.duckdb_repositories import ConflictError
from alt_agi.storage.experiment_loop import LifecycleError

CASES = [
    (NotFound("Experiment 'x' not found"), 404),
    (Conflict({"error": "X", "detail": "y"}), 409),
    (Forbidden({"error": "INSUFFICIENT_SCOPE", "required_scope": "write", "principal": "p"}), 403),
    (EnvironmentForbidden({"error": "ENVIRONMENT_FORBIDDEN"}), 403),
    (AgentWriteForbidden({"error": "AGENT_WRITE_FORBIDDEN"}), 403),
    (ValidationFailed({"errors": ["a"]}), 422),
    (RateLimited("slow down", headers={"Retry-After": "7"}), 429),
    (ServiceUnavailable(None), 503),
    (ConflictError("rid", "Snapshot 'rid' exists with different content"), 409),
    (ConflictError("rid"), 409),
    (LifecycleError("status is QUEUED, expected PR_OPENED"), 409),
    (ExtractorRunConflict("run_id 'r' already recorded with different content"), 409),
]


def _client(exc: Exception) -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/boom")
    async def boom():
        raise exc

    return TestClient(app)


@pytest.mark.parametrize(("exc", "status"), CASES)
def test_domain_error_matches_http_exception(exc: DomainError, status: int):
    assert exc.status_code == status
    got = _client(exc).get("/boom")
    want = _client(HTTPException(status_code=status, detail=exc.detail, headers=exc.headers)).get("/boom")
    assert got.status_code == want.status_code == status
    assert got.json() == want.json()
    assert got.headers.get("retry-after") == want.headers.get("retry-after")
    assert got.headers.get("content-type") == want.headers.get("content-type")


def test_conflict_error_str_is_the_detail():
    exc = ConflictError("rid")
    assert str(exc) == exc.detail == "Conflicting record identity: rid"
    assert exc.record_id == "rid"
    assert isinstance(exc, Conflict)


def test_codes():
    assert EnvironmentForbidden.code == "ENVIRONMENT_FORBIDDEN"
    assert AgentWriteForbidden.code == "AGENT_WRITE_FORBIDDEN"
    assert DomainError.code is None


def test_no_inline_http_exception_outside_the_error_mapper():
    """Phase 3: business and router code raise domain errors; only api/errors.py builds
    HTTP exceptions (one mapping, identical bodies — pinned by tests/golden)."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "alt_agi"
    offenders = []
    for path in sorted(root.rglob("*.py")):
        if path.relative_to(root).as_posix() in {"api/errors.py", "contracts/errors.py"}:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Name) and node.id == "HTTPException":
                offenders.append(f"{path.relative_to(root)}:{node.lineno}")
    assert offenders == []
