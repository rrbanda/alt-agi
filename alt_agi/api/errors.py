"""The one place domain exceptions become HTTP responses (plan S8).

``register_exception_handlers(app)`` maps every ``alt_agi.contracts.errors.DomainError``
(including storage's ``ConflictError``) to exactly the response FastAPI's own
``HTTPException`` handler would give for ``HTTPException(exc.status_code, exc.detail,
exc.headers)``: ``{"detail": <detail>}`` with the same status code and headers. Raising a
domain error instead of an ``HTTPException`` therefore never changes a response body.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from alt_agi.contracts.errors import DomainError


def to_http_exception(exc: DomainError) -> StarletteHTTPException:
    return StarletteHTTPException(status_code=exc.status_code, detail=exc.detail, headers=exc.headers)


async def domain_error_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, DomainError)  # registered for DomainError only
    return await http_exception_handler(request, to_http_exception(exc))


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, domain_error_handler)
