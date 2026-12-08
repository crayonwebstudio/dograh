"""Health, contract section 8 (ADAPT).

Returns the contract shape (status, timestamp, postgres, redis,
version) by probing Dograh's own health data plus the database and
Redis. No auth is required for this endpoint, matching Dograh's own
public /api/v1/health.

NOTE for the coordinator: Dograh already serves GET /api/v1/health
from api/routes/main.py. This adapter route must be registered before
that router, or the coordinator must resolve the path clash, or the
Dograh health shape will shadow this contract shape.
"""

from datetime import UTC, datetime

from fastapi import APIRouter

from api.constants import APP_VERSION
from api.services.omnibot import dograh_client

router = APIRouter()


@router.get("/health")
async def health():
    postgres_ok = await dograh_client.check_db()
    redis_ok = await dograh_client.check_redis()
    status = "ok" if postgres_ok and redis_ok else "degraded"
    return {
        "status": status,
        "timestamp": datetime.now(UTC).isoformat(),
        "postgres": "ok" if postgres_ok else "down",
        "redis": "ok" if redis_ok else "down",
        "version": APP_VERSION,
    }
