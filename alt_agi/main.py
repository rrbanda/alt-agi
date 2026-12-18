"""FastAPI application entrypoint — DuckDB persistence."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
import uuid as _uuid
from contextlib import asynccontextmanager

import structlog
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request as _Request

from alt_agi.api.errors import register_exception_handlers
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
from alt_agi.storage.duckdb_database import DuckDatabase, get_duck, set_duck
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
from alt_agi.api.risk import router as risk_router, load_halt_state
from alt_agi.api.audit import router as audit_router, AdminAuditMiddleware
from alt_agi.api.backup import router as backup_router
from alt_agi.api.extractors import router as extractors_router
from alt_agi.api.event_risk import router as event_risk_router
from alt_agi.api.ops import router as ops_router
from alt_agi.api.agent_runs import router as agent_runs_router
from alt_agi.api.copilot import router as copilot_router
from alt_agi.api.agent_value import router as agent_value_router
from alt_agi.api.auth import (
    LEGACY_PRINCIPAL,
    TokenConfigError,
    configured_tokens,
    known_default_tokens_in_use,
    require_token,
)
from alt_agi.api.ratelimit import heavy_analytics_limit, market_data_limit, validate_limits
from alt_agi.storage import backup as backup_mod
from alt_agi.pipeline import runner as pipeline_runner
from alt_agi.ops import freshness as freshness_mod

logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(message)s",  # structlog renders the full structured line
)
logger = logging.getLogger(__name__)


def _pipeline_token_problem() -> str | None:
    """Why the in-process pipeline could not publish with its token, or None.

    The token (ALT_AGI_PIPELINE_API_TOKEN, falling back to ALT_AGI_API_TOKEN) must
    authenticate to a write-scoped principal listed in ALT_AGI_DETERMINISTIC_PRODUCERS;
    otherwise every pipeline publish is refused (401/403) and the ORB worker silently
    falls back to baseline. The token value itself is never logged.
    """
    from alt_agi.api.auth import authenticate  # noqa: PLC0415
    from alt_agi.services.provenance import deterministic_producers  # noqa: PLC0415

    token = settings.pipeline_token
    if not token:
        return (
            "PIPELINE_ENABLED=true but no pipeline token is set "
            "(ALT_AGI_PIPELINE_API_TOKEN, or legacy ALT_AGI_API_TOKEN)"
        )
    principal = authenticate(token)
    if principal is None:
        return "PIPELINE_ENABLED=true but the pipeline token matches no configured API token"
    if not principal.has("write"):
        return f"PIPELINE_ENABLED=true but the pipeline token's principal {principal.name!r} lacks write scope"
    producers = deterministic_producers()
    if principal.name not in producers:
        return (
            f"PIPELINE_ENABLED=true but the pipeline token's principal {principal.name!r} is "
            f"not in ALT_AGI_DETERMINISTIC_PRODUCERS {sorted(producers)}"
        )
    return None


def _agent_tier_problems(tokens) -> list[str]:
    """Why the (mandatory) agent tier could not run, or [] when it is fully configured.

    Owner mandate: the advisory agent tier is ON in every deployment. It needs a gateway
    (AGENT_URL + AGENT_API_KEY), the in-process MCP server (its only interface) and a
    write-scoped — never admin — agent principal in ALT_AGI_API_TOKENS. No secret values
    are included in the messages.
    """
    from alt_agi.services.provenance import agent_principals  # noqa: PLC0415
    from alt_agi.config import KNOWN_DEFAULT_TOKENS  # noqa: PLC0415

    problems: list[str] = []
    if not settings.AGENT_URL:
        problems.append("ALT_AGI_AGENT_URL is not set (agent gateway)")
    if not settings.AGENT_API_KEY:
        problems.append("ALT_AGI_AGENT_API_KEY is not set (agent gateway bearer)")
    elif settings.AGENT_API_KEY.strip() in KNOWN_DEFAULT_TOKENS:
        problems.append("ALT_AGI_AGENT_API_KEY is a known default/placeholder value")
    if not settings.mcp_enabled:
        problems.append("MCP is disabled (ALT_AGI_MCP_ENABLED=false) — the agent has no tools")
    from alt_agi.agent_tier.service import parse_schedule  # noqa: PLC0415

    try:
        if not parse_schedule():
            problems.append("ALT_AGI_AGENT_SCHEDULE is empty — no post-close agent runs")
    except ValueError as exc:
        problems.append(str(exc))
    if settings.AGENT_DAILY_TOKEN_BUDGET < 0 or settings.AGENT_MAX_TOKENS_PER_RUN < 0:
        problems.append("ALT_AGI_AGENT_*_TOKEN settings must be >= 0 (0 = unlimited)")
    elif (
        settings.AGENT_DAILY_TOKEN_BUDGET > 0 and settings.AGENT_MAX_TOKENS_PER_RUN > settings.AGENT_DAILY_TOKEN_BUDGET
    ):
        problems.append("ALT_AGI_AGENT_MAX_TOKENS_PER_RUN exceeds ALT_AGI_AGENT_DAILY_TOKEN_BUDGET")
    names = agent_principals()
    agents = [e for e in tokens if e.name in names]
    writers = [e for e in agents if {"write", "admin"} & set(e.scopes)]
    if not writers:
        problems.append(f"no ALT_AGI_AGENT_PRINCIPALS principal {sorted(names)} with write scope in ALT_AGI_API_TOKENS")
    admins = sorted(e.name for e in agents if "admin" in e.scopes)
    if admins:
        problems.append(f"agent principal(s) {admins} hold admin scope — agents get write only")
    env = settings.AGENT_SCHEDULE_ENVIRONMENT
    if env not in ("paper", "live"):
        problems.append(f"ALT_AGI_AGENT_SCHEDULE_ENVIRONMENT must be paper or live, got {env!r}")
    else:
        # Scheduled runs read and publish in this environment with the agent's token:
        # outside its environments list every read/write would be ENVIRONMENT_FORBIDDEN.
        restricted = [e for e in writers if e.environments is not None and env not in e.environments]
        if restricted:
            problems.append(
                f"ALT_AGI_AGENT_SCHEDULE_ENVIRONMENT={env!r} is outside the environments list of agent "
                f"principal(s) {sorted(e.name for e in restricted)} "
                f"({sorted(set().union(*(e.environments or () for e in restricted)))}) — scheduled runs "
                "could not read or publish"
            )
    return problems


def _experiment_role_problems(tokens=()) -> list[str]:
    """Experiment runner / promoter / issue-filer / monitoring principals must be dedicated identities: never
    an agent principal (the agent would grade its own proposals) nor, for the experiment roles,
    a deterministic producer; none may be a CANDIDATES snapshot producer, and a configured role
    token must hold exactly the write scope (never admin: role tokens live in host env files)."""
    from alt_agi.api.experiments import promoter_principals, runner_principals  # noqa: PLC0415
    from alt_agi.services.provenance import _csv, agent_principals, deterministic_producers  # noqa: PLC0415

    problems = []
    for role, names in (
        ("EXPERIMENT_RUNNER_PRINCIPALS", runner_principals()),
        ("EXPERIMENT_PROMOTER_PRINCIPALS", promoter_principals()),
    ):
        clash = sorted(names & (agent_principals() | deterministic_producers()))
        if clash:
            problems.append(f"ALT_AGI_{role} {clash} overlap agent principals / deterministic producers")
    # Runner and promoter are separate duties: the runner produces the evidence a promotion
    # is judged on, so one identity must not hold both roles.
    clash = sorted(runner_principals() & promoter_principals())
    if clash:
        problems.append(
            f"ALT_AGI_EXPERIMENT_RUNNER_PRINCIPALS and ALT_AGI_EXPERIMENT_PROMOTER_PRINCIPALS "
            f"overlap: {clash} (runner and promoter must be distinct principals)"
        )
    # The issue filer records escalated agent findings as GitHub issues: never an agent
    # principal (the agent must not confirm its own findings; the endpoint 403s it anyway).
    clash = sorted(settings.issue_filer_principals & agent_principals())
    if clash:
        problems.append(f"ALT_AGI_ISSUE_FILER_PRINCIPALS {clash} overlap agent principals")
    # Monitoring (Alertmanager webhook + /metrics scrape): never an agent / deterministic producer.
    monitoring = set(settings.monitoring_principals)
    clash = sorted(monitoring & (agent_principals() | deterministic_producers()))
    if clash:
        problems.append(f"ALT_AGI_MONITORING_PRINCIPALS {clash} overlap agent principals / deterministic producers")
    # Worker alert senders: not an agent (it must not forge worker alerts) nor a role principal
    # (role confinement would 403 every post).
    workers = set(settings.worker_alert_principals)
    clash = sorted(workers & agent_principals())
    if clash:
        problems.append(f"ALT_AGI_WORKER_ALERT_PRINCIPALS {clash} overlap agent principals")
    roles = runner_principals() | promoter_principals() | set(settings.issue_filer_principals) | monitoring
    clash = sorted(workers & roles)
    if clash:
        problems.append(f"ALT_AGI_WORKER_ALERT_PRINCIPALS {clash} are role principals (confined)")
    # Strategy Copilot requesters: human / UI identities only — an agent would spawn its own runs,
    # a role principal is confined away from the endpoint, a deterministic producer is the pipeline.
    clash = sorted(set(settings.copilot_principals) & (agent_principals() | deterministic_producers() | roles))
    if clash:
        problems.append(
            f"ALT_AGI_COPILOT_PRINCIPALS {clash} overlap agent / role principals or deterministic producers"
        )
    clash = sorted(roles & _csv(settings.CANDIDATE_SNAPSHOT_PRODUCERS))
    if clash:
        problems.append(f"role principal(s) {clash} are listed in ALT_AGI_CANDIDATE_SNAPSHOT_PRODUCERS")
    bad_scopes = sorted(e.name for e in tokens if e.name in roles and set(e.scopes) != {"write"})
    if bad_scopes:
        problems.append(
            f"role principal(s) {bad_scopes} must hold exactly the write scope in "
            "ALT_AGI_API_TOKENS (not read-only, not admin)"
        )
    return problems


def _pipeline_environment_problem() -> str | None:
    """PIPELINE_ENVIRONMENTS the pipeline principal may not read (every poll would 403)."""
    from alt_agi.api.auth import authenticate  # noqa: PLC0415

    principal = authenticate(settings.pipeline_token) if settings.pipeline_token else None
    allowed = getattr(principal, "environments", None)
    if principal is None or allowed is None:
        return None
    denied = [e for e in settings.pipeline_environments if e not in allowed]
    if denied:
        return (
            f"ALT_AGI_PIPELINE_ENVIRONMENTS includes {denied} but the pipeline principal "
            f"{principal.name!r} is restricted to {sorted(allowed)}"
        )
    return None


def _validate_startup_config() -> None:
    """Refuse unsafe production configuration; warn on risky non-production config."""
    try:
        tokens = configured_tokens()
    except TokenConfigError as exc:
        raise RuntimeError(f"Invalid token configuration: {exc}") from None
    validate_limits()
    try:
        settings.pipeline_environments
    except ValueError as exc:
        raise RuntimeError(str(exc)) from None
    if settings.PIPELINE_ENABLED and tokens:
        env_problem = _pipeline_environment_problem()
        if env_problem:
            logger.warning("config: %s — those polls would fail with 403", env_problem)

    if settings.API_TOKEN:
        logger.warning(
            "config: ALT_AGI_API_TOKEN is DEPRECATED (single shared full-access token, principal=%s). "
            "Migrate consumers to scoped ALT_AGI_API_TOKENS entries.",
            LEGACY_PRINCIPAL,
        )

    origins = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()]
    defaults_in_use = known_default_tokens_in_use() if tokens else []

    if settings.ENVIRONMENT == "production":
        problems = []
        if not tokens:
            problems.append("no API token configured (set ALT_AGI_API_TOKENS or ALT_AGI_API_TOKEN)")
        if defaults_in_use:
            problems.append(f"known default/placeholder token in use for: {', '.join(defaults_in_use)}")
        if "*" in origins:
            problems.append('ALT_AGI_CORS_ORIGINS="*" is not allowed in production')
        if settings.PIPELINE_ENABLED and tokens:
            pipeline_problem = _pipeline_token_problem()
            if pipeline_problem:
                problems.append(pipeline_problem)
        problems += _experiment_role_problems(tokens)
        if settings.agent_required:
            problems += [f"agent tier required: {p}" for p in _agent_tier_problems(tokens)]
        else:
            logger.warning(
                "config: ALT_AGI_AGENT_REQUIRED=false in production — the owner mandate "
                "requires the advisory agent tier ON in every deployment"
            )
        if problems:
            raise RuntimeError("Refusing to start in production: " + "; ".join(problems))
        if not origins:
            logger.info("config: ALT_AGI_CORS_ORIGINS empty — browser cross-origin access blocked")
    elif defaults_in_use:
        logger.warning(
            "config: known default token in use for %s — never use in production", ", ".join(defaults_in_use)
        )
    if settings.ENVIRONMENT != "production" and settings.PIPELINE_ENABLED and tokens and settings.require_auth:
        pipeline_problem = _pipeline_token_problem()
        if pipeline_problem:
            logger.warning("config: %s — pipeline publishes will fail", pipeline_problem)
    if settings.ENVIRONMENT != "production":
        for problem in _experiment_role_problems(tokens):
            logger.warning("config: %s — those principals get 403 on those endpoints", problem)
    if not tokens and settings.ENVIRONMENT not in ("test", "fixture"):
        logger.warning("config: no API tokens configured — all authenticated endpoints return 503")
    if not settings.SEC_EDGAR_USER_AGENT:
        logger.warning("config: ALT_AGI_SEC_EDGAR_USER_AGENT is unset — SEC EDGAR requests may be throttled")
    try:
        from alt_agi.observability import AGENT_TIER_REQUIRED  # noqa: PLC0415

        AGENT_TIER_REQUIRED.set(1 if settings.agent_required else 0)
    except Exception:
        pass
    if settings.ENVIRONMENT != "production" and not settings.is_test:
        for problem in _agent_tier_problems(tokens):
            logger.warning(
                "config: agent tier %s: %s", "REQUIRED" if settings.agent_required else "mandated ON", problem
            )
    if settings.mcp_enabled and not settings.AGENT_URL:
        logger.info("config: MCP_ENABLED=true without AGENT_URL — /mcp is served for an external agent")


@asynccontextmanager
async def lifespan(app: FastAPI):
    _validate_startup_config()
    db = DuckDatabase(settings.db_url)
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    logger.info("Intelligence API started env=%s db=%s (DuckDB)", settings.ENVIRONMENT, settings.db_url)
    # Restore the persisted kill-switch state (a halted system stays halted).
    halt_state = await load_halt_state(db, force=True)
    logger.info("risk: trading_allowed=%s (restored from DuckDB)", halt_state["trading_allowed"])

    backup_task = None
    if settings.BACKUP_SCHEDULE_ENABLED and settings.db_url != ":memory:":
        backup_task = asyncio.create_task(
            backup_mod.run_backup_schedule(
                get_duck,
                settings.BACKUP_DIR,
                settings.BACKUP_RETENTION_COUNT,
                settings.BACKUP_SCHEDULE_TIME_ET,
            )
        )

    purge_task = None
    if settings.PURGE_SCHEDULE_ENABLED and settings.db_url != ":memory:":
        from alt_agi.ops.purge import run_purge_schedule  # noqa: PLC0415

        purge_task = asyncio.create_task(run_purge_schedule(get_duck, settings.PURGE_SCHEDULE_TIME_ET))

    # Freshness / DB-size gauges for Prometheus (cheap DuckDB reads once a minute).
    freshness_task = asyncio.create_task(freshness_mod.run_monitor(get_duck))

    pipeline_task = None
    if settings.PIPELINE_ENABLED:
        pipeline_task = asyncio.create_task(pipeline_runner.run_forever())
        logger.info(
            "Intelligence pipeline started poll_interval=%ds max_runtime=%ds",
            settings.PIPELINE_POLL_INTERVAL_SECONDS,
            settings.PIPELINE_MAX_RUNTIME_SECONDS,
        )

    # Agent tier (off the order path): post-close debrief scheduler.
    # The loop always runs (gateway probe + agent metrics, so a missing tier is visible
    # to the alert rules); it schedules runs only when AGENT_URL is set.
    from alt_agi.agent_tier import service as agent_service  # noqa: PLC0415

    agent_task = asyncio.create_task(agent_service.run_scheduler())
    if settings.AGENT_URL:
        logger.info(
            "Agent tier enabled (post-close schedule %r, on-demand via POST /v1/agent/runs)", settings.AGENT_SCHEDULE
        )
    else:
        logger.warning(
            "Agent tier NOT configured (ALT_AGI_AGENT_URL unset) — mandated ON; "
            "scheduled-run alerts will fire on trading days"
        )

    async with contextlib.AsyncExitStack() as stack:
        if settings.mcp_enabled:
            from alt_agi.mcp_server.asgi import mcp_lifespan  # noqa: PLC0415

            await stack.enter_async_context(mcp_lifespan())
        yield

    await agent_service.shutdown()
    for task in (pipeline_task, backup_task, purge_task, freshness_task, agent_task):
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    if pipeline_task is not None:
        logger.info("Intelligence pipeline stopped")
    pipeline_runner.shutdown_executor()

    db.close()
    logger.info("Intelligence API stopped")


app = FastAPI(
    title="Altoguarda Intelligence API",
    version="0.2.0",
    description="Agentic Intelligence Engine — DuckDB persistence, LLM-agnostic intelligence layer",
    lifespan=lifespan,
    docs_url="/docs" if settings.DOCS_ENABLED else None,
    redoc_url="/redoc" if settings.DOCS_ENABLED else None,
    openapi_url="/openapi.json" if settings.DOCS_ENABLED else None,
)

# Domain exceptions (ConflictError, Forbidden, ...) -> HTTP, in one place.
register_exception_handlers(app)

# Rate limiting — per-principal limits on upstream-provider fan-out endpoints only.
# Applied as router dependencies below (see alt_agi/api/ratelimit.py).

# Prometheus metrics — GET /metrics. Requires a read-scope token unless
# ALT_AGI_METRICS_PUBLIC=true (scraper on a trusted network).
from prometheus_fastapi_instrumentator import Instrumentator  # noqa: E402

Instrumentator().instrument(app).expose(
    app,
    include_in_schema=True,
    tags=["observability"],
    dependencies=[] if settings.METRICS_PUBLIC else [Depends(require_token)],
)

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


_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def _safe_request_id(raw: str | None) -> str:
    """Echo a client X-Request-ID only if it is short and log/header safe."""
    if raw and _REQUEST_ID_RE.match(raw):
        return raw
    return _uuid.uuid4().hex[:16]


class _RequestIDMiddleware(BaseHTTPMiddleware):
    """Log every HTTP request with timing; attach X-Request-ID for correlation."""

    async def dispatch(self, request: _Request, call_next):
        structlog.contextvars.clear_contextvars()
        request_id = _safe_request_id(request.headers.get("X-Request-ID"))
        request.state.request_id = request_id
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


app.add_middleware(AdminAuditMiddleware)
app.add_middleware(_RequestIDMiddleware)
# Outermost: reject oversized bodies before any middleware (audit) reads them.
from alt_agi.api.bodylimit import BodySizeLimitMiddleware  # noqa: E402

app.add_middleware(BodySizeLimitMiddleware)

app.include_router(health_router)
app.include_router(skills_router, dependencies=[Depends(require_token)])
app.include_router(snapshots_router)
app.include_router(intelligence_router)
app.include_router(premarket_router)
app.include_router(analytics_router, dependencies=[Depends(heavy_analytics_limit)])
app.include_router(experiments_router)
app.include_router(imports_router)
app.include_router(quarantine_router)
app.include_router(market_data_router, dependencies=[Depends(market_data_limit)])
app.include_router(db_admin_router)
app.include_router(pipeline_router)
app.include_router(session_router)
app.include_router(risk_router)
app.include_router(audit_router)
app.include_router(extractors_router)
app.include_router(backup_router)
app.include_router(event_risk_router, dependencies=[Depends(market_data_limit)])
app.include_router(ops_router)
app.include_router(agent_runs_router)
app.include_router(copilot_router)
app.include_router(agent_value_router)

# MCP server (streamable HTTP) — the agent tier's only interface to alt-agi. The route
# is always registered; McpEndpoint answers 404 unless settings.mcp_enabled (MCP_ENABLED,
# or derived from AGENT_URL), so the flag is evaluated at request time.
from starlette.routing import Route as _Route  # noqa: E402
from alt_agi.mcp_server.asgi import McpEndpoint  # noqa: E402

app.router.routes.append(_Route("/mcp", endpoint=McpEndpoint(), include_in_schema=False))
