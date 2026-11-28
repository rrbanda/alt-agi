from fastapi import APIRouter
from alt_agi.storage.database import get_db

router = APIRouter()


@router.get("/health")
async def health() -> dict:
    db = get_db()
    db_ok = await db.ready()
    return {
        "status": "ok" if db_ok else "degraded",
        "database": "ready" if db_ok else "unavailable",
        "schema_version": "v1",
    }
