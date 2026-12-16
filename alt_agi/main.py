"""FastAPI application entrypoint — DuckDB persistence."""
from __future__ import annotations

import asyncio
import logging
import time
import uuid as _uuid
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request as _FastAPIRequest
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request as _Request

from alt_agi.config import settings

# ---------------------------------------------------------------------------
# Structlog — configure once at import time.
# Production uses JSONRenderer for log aggregation (Loki, Datadog, CloudWatch).
# Development uses ConsoleRenderer for human-readable output.
# ---------------------------------------------------------------------------
_use_json_logs = settings.ENVIRONMENT == "production"
structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.ExtraAdder(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.JSONRenderer() if _use_json_logs else structlog.dev.ConsoleRenderer(),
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
from alt_agi.api.risk import router as risk_router
from alt_agi.pipeline import runner as pipeline_runner

logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(message)s",   # structlog renders the full structured line
)
logger = logging.getLogger(__name__)


def _validate_startup_config() -> None:
    """Log warnings for missing optional config and raise for critical invariants."""
    if settings.ENVIRONMENT == "production":
        if not settings.API_TOKEN:
            raise RuntimeError(
                "ALT_AGI_API_TOKEN is required when ENVIRONMENT=production. "
                "Set a strong token to protect the API."
            )
        if settings.CORS_ORIGINS in ("*", ""):
            logger.warning(
                "config: ALT_AGI_CORS_ORIGINS is not set for production — "
                "set it to your dashboard origin, e.g. https://dashboard.example.com"
            )
    if not settings.API_TOKEN and settings.ENVIRONMENT not in ("test", "fixture", "development"):
        logger.warning("config: ALT_AGI_API_TOKEN is empty — API is unauthenticated")
    if not settings.SEC_EDGAR_USER_AGENT:
        logger.warning("config: SEC_EDGAR_USER_AGENT is unset — SEC EDGAR requests may be throttled")
    if settings.PIPELINE_ENABLED and not settings.LLM_API_URL and not settings.PIPELINE_HERMES_URL:
        logger.info("config: pipeline enabled without LLM URL — deterministic tier only")


@asynccontextmanager
async def lifespan(app: FastAPI):
    _validate_startup_config()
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
    description="Agentic Intelligence Engine — DuckDB persistence, LLM-agnostic intelligence layer",
    lifespan=lifespan,
)

# Rate limiting — token bucket per request IP, applied to analytics and write endpoints
from slowapi import Limiter, _rate_limit_exceeded_handler  # noqa: PLC0415, E402
from slowapi.util import get_remote_address  # noqa: PLC0415, E402
from slowapi.errors import RateLimitExceeded  # noqa: PLC0415, E402

limiter = Limiter(key_func=get_remote_address)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Prometheus metrics — scrape at GET /metrics
from prometheus_fastapi_instrumentator import Instrumentator  # noqa: PLC0415, E402
Instrumentator().instrument(app).expose(app, include_in_schema=True, tags=["observability"])

# CORS — allow browser-based UIs to call the API
# Configure ALT_AGI_CORS_ORIGINS to restrict to specific origins in production.
# Empty string disables cross-origin access (safe default for production).
_raw_origins = settings.CORS_ORIGINS.strip()
if _raw_origins == "*":
    _cors_origins = ["*"]
elif _raw_origins:
    _cors_origins = [o.strip() for o in _raw_origins.split(",") if o.strip()]
else:
    _cors_origins = []  # block all cross-origin (production default)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=bool(_cors_origins) and "*" not in _cors_origins,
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
app.include_router(risk_router)
