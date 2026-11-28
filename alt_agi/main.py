"""FastAPI application entrypoint."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from alt_agi.config import settings
from alt_agi.storage.database import Database, set_db
from alt_agi.api.health import router as health_router
from alt_agi.api.skills import router as skills_router
from alt_agi.api.snapshots import router as snapshots_router
from alt_agi.api.intelligence import router as intelligence_router
from alt_agi.api.analytics import router as analytics_router
from alt_agi.api.experiments import router as experiments_router
from alt_agi.api.imports import router as imports_router

logging.basicConfig(level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO))
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db = Database(settings.db_url)
    await db.connect()
    set_db(db)
    logger.info("Intelligence API started env=%s db=%s", settings.ENVIRONMENT, settings.db_url)
    yield
    await db.close()
    logger.info("Intelligence API stopped")


app = FastAPI(
    title="Altoguarda Intelligence API",
    version="0.1.0",
    description="Agentic Intelligence Engine — read-only intelligence publication and retrieval",
    lifespan=lifespan,
)

app.include_router(health_router)
app.include_router(skills_router)
app.include_router(snapshots_router)
app.include_router(intelligence_router)
app.include_router(analytics_router)
app.include_router(experiments_router)
app.include_router(imports_router)
