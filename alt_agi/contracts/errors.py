"""Domain exceptions (refactoring plan, Phase 1 step 9; standard S8).

Business code raises these instead of ``fastapi.HTTPException``; ``alt_agi.api.errors``
maps every ``DomainError`` to HTTP in one place. The response is exactly what an
``HTTPException(status_code, detail, headers)`` produces today — ``{"detail": detail}``
with the same status and headers — so moving a raise from HTTPException to a domain
error never changes a response body (the golden tests in tests/golden prove it).

``code`` is the stable machine-readable error code where the API already has one
(``ENVIRONMENT_FORBIDDEN``, ``AGENT_WRITE_FORBIDDEN`` ...). It is metadata only: it is
not added to bodies that don't already carry it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar


class DomainError(Exception):
    """Base class: an expected, client-visible failure with an HTTP mapping."""

    status_code: ClassVar[int] = 400
    code: ClassVar[str | None] = None

    def __init__(self, detail: Any = None, *, headers: Mapping[str, str] | None = None) -> None:
        self.detail = detail
        self.headers = dict(headers) if headers else None
        super().__init__(detail if isinstance(detail, str) else repr(detail))


class ValidationFailed(DomainError):
    status_code = 422


class Unauthorized(DomainError):
    status_code = 401


class Forbidden(DomainError):
    status_code = 403


class EnvironmentForbidden(Forbidden):
    code = "ENVIRONMENT_FORBIDDEN"


class AgentWriteForbidden(Forbidden):
    code = "AGENT_WRITE_FORBIDDEN"


class NotFound(DomainError):
    status_code = 404


class Conflict(DomainError):
    status_code = 409


class RateLimited(DomainError):
    status_code = 429


class ServiceUnavailable(DomainError):
    status_code = 503


class OperationFailed(DomainError):
    """An expected operation failed server-side (e.g. a backup); the detail says why."""

    status_code = 500
