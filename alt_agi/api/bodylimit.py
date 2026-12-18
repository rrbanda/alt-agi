"""Request body size limit (pure ASGI middleware) — 413 above the configured cap.

``ALT_AGI_MAX_REQUEST_BODY_BYTES`` (default 2 MB) applies to every request, /mcp included.
``ALT_AGI_MAX_LARGE_REQUEST_BODY_BYTES`` (default 32 MB) applies to the bulk endpoints
(``LARGE_BODY_PATHS``): snapshots / intelligence records, the experiment catalog and backtest
runner results (daily R series for every arm, segment and corner).

A declared ``Content-Length`` above the cap is rejected before the body is read. A body
without one (chunked) is buffered up to the cap and rejected as soon as it exceeds it.
"""

from __future__ import annotations

import json
import re

from alt_agi.config import settings

LARGE_BODY_PATHS = re.compile(
    r"^/v1/(snapshots|intelligence|experiments/catalog|experiments/[^/]+/(runner-result|results))/?$"
)


def body_limit(path: str) -> int:
    if LARGE_BODY_PATHS.match(path):
        return max(settings.MAX_LARGE_REQUEST_BODY_BYTES, settings.MAX_REQUEST_BODY_BYTES)
    return settings.MAX_REQUEST_BODY_BYTES


async def _too_large(send, limit: int) -> None:
    body = json.dumps({"detail": {"error": "REQUEST_TOO_LARGE", "max_bytes": limit}}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class BodySizeLimitMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope.get("method") in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        limit = body_limit(scope.get("path", ""))
        declared = None
        for header, value in scope.get("headers", []):
            if header == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = None
                break
        if declared is not None:
            if declared > limit:
                await _too_large(send, limit)
                return
            await self.app(scope, receive, send)
            return
        # No Content-Length: buffer up to the limit, then replay.
        messages = []
        total = 0
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                break
            total += len(message.get("body", b""))
            if total > limit:
                await _too_large(send, limit)
                return
            if not message.get("more_body", False):
                break

        async def replay():
            if messages:
                return messages.pop(0)
            return await receive()

        await self.app(scope, replay, send)
