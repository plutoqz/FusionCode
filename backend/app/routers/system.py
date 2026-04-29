from __future__ import annotations

from fastapi import APIRouter

from app.core.config import settings
from app.db.postgres import get_cursor


router = APIRouter()


@router.get("/health")
def health() -> dict:
    with get_cursor() as cur:
        cur.execute("SELECT postgis_full_version() AS version")
        version = cur.fetchone()["version"]
    return {
        "status": "ok",
        "database": {
            "host": settings.db_host,
            "port": settings.db_port,
            "name": settings.db_name,
            "schema": settings.schema,
            "user": settings.db_user,
            "postgis": version,
        },
    }
