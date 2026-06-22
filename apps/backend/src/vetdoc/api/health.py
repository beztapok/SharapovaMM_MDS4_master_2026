import logging

import httpx
import redis.asyncio as redis_async
from fastapi import APIRouter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from vetdoc.config import get_settings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, str]:
    settings = get_settings()
    status: dict[str, str] = {"status": "ok"}

    # Postgres
    try:
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        await engine.dispose()
        status["db"] = "ok"
    except Exception as exc:
        logger.warning("DB health check failed: %s", exc)
        status["db"] = "fail"
        status["status"] = "degraded"

    # Redis
    try:
        r = redis_async.from_url(settings.redis_url)
        await r.ping()
        await r.aclose()
        status["redis"] = "ok"
    except Exception as exc:
        logger.warning("Redis health check failed: %s", exc)
        status["redis"] = "fail"
        status["status"] = "degraded"

    # ChromaDB
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"http://{settings.chroma_host}:{settings.chroma_port}/api/v2/heartbeat"
            )
            resp.raise_for_status()
        status["chroma"] = "ok"
    except Exception as exc:
        logger.warning("Chroma health check failed: %s", exc)
        status["chroma"] = "fail"
        status["status"] = "degraded"

    return status
