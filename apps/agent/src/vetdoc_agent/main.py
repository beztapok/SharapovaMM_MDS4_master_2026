"""VetDoc Agent — FastAPI entry point.

Lifespan responsibilities (Sprint 6):
  * Open the LangGraph PostgresSaver pool (psycopg) for FR-5
    conversational memory.
  * Compile the StateGraph WITH the checkpointer and stash on
    `app.state.graph` so request handlers reuse one compile.
  * The stateless `get_compiled_graph()` stays available for tests /
    curl that don't pass a session_id.

CORS keeps the Vite dev origin only — Phase 2 stays single-user
localhost per spec.md §6 Q8.
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from vetdoc_agent.api.conflicts import router as conflicts_router
from vetdoc_agent.api.taxonomy_suggestions import (
    router as taxonomy_suggestions_router,
)
from vetdoc_agent.api.graph_health import router as graph_health_router
from vetdoc_agent.api.graph_stats import router as graph_stats_router
from vetdoc_agent.api.health import router as health_router
from vetdoc_agent.api.logs import router as logs_router
from vetdoc_agent.api.query import router as query_router
from vetdoc_agent.api.stream import router as stream_router
from vetdoc_agent.config import get_settings
from vetdoc_agent.graph.builder import compile_graph
from vetdoc_agent.infrastructure.checkpointer import lifespan_checkpointer
from vetdoc_agent.infrastructure.neo4j_client import lifespan_neo4j

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    logger.info(
        "VetDoc agent starting in %s mode (Bedrock model: %s, port: %d)",
        settings.app_env, settings.agent_llm_model_id, settings.agent_port,
    )

    async with lifespan_checkpointer() as saver, lifespan_neo4j() as neo4j:
        app.state.checkpointer = saver
        app.state.graph = compile_graph(checkpointer=saver)
        app.state.neo4j = neo4j
        logger.info(
            "LangGraph compiled with PostgresSaver checkpointer (Sprint 6); "
            "Neo4j driver connected (Phase 3 Sprint 0)"
        )
        yield

    logger.info("VetDoc agent shutting down")


app = FastAPI(
    title="VetDoc Agent",
    version="0.1.0",
    description=(
        "Phase 2 Agentic RAG service. Answers veterinary call-center "
        "operator queries from the vetted ChromaDB corpus. "
        "See specs/phase-2-rag/ for design contract."
    ),
    lifespan=lifespan,
    docs_url="/api/agent/docs",
    openapi_url="/api/agent/openapi.json",
)

# CORS — same allowlist as backend (single Vite dev server origin in dev,
# same-origin nginx proxy in prod). Phase 2 stays single-user localhost
# per spec.md §6 Q8.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# All agent endpoints live under /api/agent/* so the Vite proxy rule
# `/api/agent → agent-api:8002` matches before the broader `/api → backend:8000`.
app.include_router(health_router, prefix="/api/agent")
app.include_router(query_router, prefix="/api/agent")
app.include_router(stream_router, prefix="/api/agent")
app.include_router(logs_router, prefix="/api/agent")
app.include_router(graph_health_router, prefix="/api/agent")
app.include_router(graph_stats_router, prefix="/api/agent")
app.include_router(conflicts_router, prefix="/api/agent")
app.include_router(taxonomy_suggestions_router, prefix="/api/agent")
