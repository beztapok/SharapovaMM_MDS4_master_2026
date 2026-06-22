"""Agent health endpoint — mirrors backend pattern but checks agent-specific deps.

Sprint 0 baseline: only verifies infrastructure reach (DB, Chroma, Bedrock
listFoundationModels). Sprint 1+ adds e5 encoder readiness + LangGraph
checkpointer reachability.
"""

import logging

import httpx
from fastapi import APIRouter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from vetdoc_agent.config import get_settings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, str]:
    """Lightweight readiness probe — Sprint 0 version.

    Returns aggregated status; if any dep fails, the top-level ``status``
    becomes ``"degraded"`` but the response is still 200 (so the dev shell
    can see exactly which sub-system is down).
    """
    settings = get_settings()
    out: dict[str, str] = {
        "status": "ok",
        "service": "agent-api",
        "sprint": "0",
    }

    # ── Postgres ─────────────────────────────────────────────────────────────
    try:
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        await engine.dispose()
        out["db"] = "ok"
    except Exception as exc:
        logger.warning("DB health check failed: %s", exc)
        out["db"] = "fail"
        out["status"] = "degraded"

    # ── ChromaDB ─────────────────────────────────────────────────────────────
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"http://{settings.chroma_host}:{settings.chroma_port}/api/v2/heartbeat"
            )
            resp.raise_for_status()
        out["chroma"] = "ok"
    except Exception as exc:
        logger.warning("Chroma health check failed: %s", exc)
        out["chroma"] = "fail"
        out["status"] = "degraded"

    # ── Bedrock (presence of credentials, not invocation) ────────────────────
    # Lightweight check: we don't call Bedrock here on every health probe —
    # listFoundationModels would be slow and incur API quota. Sprint 1 wires
    # actual LLM client init at startup; for now just confirm boto3 imports
    # and the region env var is set.
    try:
        import boto3  # noqa: F401

        sts = boto3.client("sts", region_name=settings.aws_region)
        identity = sts.get_caller_identity()
        out["bedrock_iam"] = identity["Arn"].split(":")[-1][:40]  # truncated
    except Exception as exc:
        logger.warning("Bedrock IAM check failed: %s", exc)
        out["bedrock_iam"] = "fail"
        out["status"] = "degraded"

    out["llm_model"] = settings.agent_llm_model_id

    return out
