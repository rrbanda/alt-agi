from fastapi import APIRouter
from alt_agi.storage.duckdb_database import get_duck

router = APIRouter()


@router.get("/health")
async def health() -> dict:
    db = get_duck()
    db_ok = await db.ready()
    return {
        "status": "ok" if db_ok else "degraded",
        "database": "ready" if db_ok else "unavailable",
        "schema_version": "v1",
        "db_engine": "duckdb",
    }
