"""FastAPI application entrypoint — DuckDB persistence."""
from __future__ import annotations

import asyncio
import logging
import time
import uuid as _uuid
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request as _Request

from alt_agi.config import settings

# ---------------------------------------------------------------------------
# Structlog — configure once at import time.
# Wraps existing logging.getLogger() calls — zero migration needed.
# Async-safe context binding via contextvars propagates snap_id,
# session_date, strategy_id, request_id to every log line automatically.
# ---------------------------------------------------------------------------
structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.ExtraAdder(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.dev.ConsoleRenderer(),   # swap to JSONRenderer() for log aggregation
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
    cache_logger_on_first_use=True,
)
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck
from alt_agi.api.health import router as health_router
from alt_agi.api.skills import router as skills_router
from alt_agi.api.snapshots import router as snapshots_router
from alt_agi.api.intelligence import router as intelligence_router, premarket_router
from alt_agi.api.analytics import router as analytics_router
from alt_agi.api.experiments import router as experiments_router
from alt_agi.api.imports import router as imports_router
from alt_agi.api.quarantine import router as quarantine_router
from alt_agi.api.market_data import router as market_data_router
from alt_agi.api.db_admin import router as db_admin_router
from alt_agi.api.pipeline import router as pipeline_router
from alt_agi.api.session import router as session_router
from alt_agi.pipeline import runner as pipeline_runner

logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(message)s",   # structlog renders the full structured line
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db = DuckDatabase(settings.db_url)
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    logger.info(
        "Intelligence API started env=%s db=%s (DuckDB)", settings.ENVIRONMENT, settings.db_url
    )

    pipeline_task = None
    if settings.PIPELINE_ENABLED:
        pipeline_task = asyncio.create_task(pipeline_runner.run_forever())
        logger.info(
            "Intelligence pipeline started poll_interval=%ds max_runtime=%ds",
            settings.PIPELINE_POLL_INTERVAL_SECONDS,
            settings.PIPELINE_MAX_RUNTIME_SECONDS,
        )

    yield

    if pipeline_task is not None:
        pipeline_task.cancel()
        try:
            await pipeline_task
        except asyncio.CancelledError:
            pass
        logger.info("Intelligence pipeline stopped")

    db.close()
    logger.info("Intelligence API stopped")


app = FastAPI(
    title="Altoguarda Intelligence API",
    version="0.2.0",
    description="Agentic Intelligence Engine — DuckDB persistence, Hermes-native skills",
    lifespan=lifespan,
)

# CORS — allow browser-based UIs to call the API
# Configure ALT_AGI_CORS_ORIGINS to restrict to specific origins in production
_cors_origins = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


class _RequestIDMiddleware(BaseHTTPMiddleware):
    """Log every HTTP request with timing; attach X-Request-ID for correlation."""
    async def dispatch(self, request: _Request, call_next):
        structlog.contextvars.clear_contextvars()
        request_id = request.headers.get("X-Request-ID", str(_uuid.uuid4())[:8])
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            method=request.method,
            path=request.url.path,
        )
        t0 = time.monotonic()
        response = await call_next(request)
        ms = round((time.monotonic() - t0) * 1000)
        structlog.contextvars.bind_contextvars(status=response.status_code, ms=ms)
        if request.url.path != "/health":
            structlog.get_logger().info("http_request")
        response.headers["X-Request-ID"] = request_id
        return response


app.add_middleware(_RequestIDMiddleware)

app.include_router(health_router)
app.include_router(skills_router)
app.include_router(snapshots_router)
app.include_router(intelligence_router)
app.include_router(premarket_router)
app.include_router(analytics_router)
app.include_router(experiments_router)
app.include_router(imports_router)
app.include_router(quarantine_router)
app.include_router(market_data_router)
app.include_router(db_admin_router)
app.include_router(pipeline_router)
app.include_router(session_router)
