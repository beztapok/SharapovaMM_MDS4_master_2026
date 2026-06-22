import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from vetdoc.api.chunks import router as chunks_router
from vetdoc.api.correction_rules import router as correction_rules_router
from vetdoc.api.documents import router as documents_router
from vetdoc.api.element_overrides import (
    page_router as element_overrides_page_router,
    router as element_overrides_router,
)
from vetdoc.api.health import router as health_router
from vetdoc.api.ingest import router as ingest_router
from vetdoc.api.llm_curator import router as llm_curator_router
from vetdoc.api.metadata import router as metadata_router
from vetdoc.api.parse_review import router as parse_review_router
from vetdoc.api.structured_content import router as structured_content_router
from vetdoc.api.vlm import doc_router as vlm_doc_router
from vetdoc.api.vlm import global_router as vlm_global_router
from vetdoc.config import get_settings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    logger.info("VetDoc backend starting in %s mode", settings.app_env)
    yield
    logger.info("VetDoc backend shutting down")


app = FastAPI(
    title="VetDoc QA Pipeline",
    version="0.1.0",
    description="Backend API for veterinary document QA before RAG ingest (Phase 1).",
    lifespan=lifespan,
)

# Dev-only CORS — Vite dev server (5173) talking directly to backend (8000).
# In prod the frontend nginx proxies /api/* and same-origin applies.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router, prefix="/api")
app.include_router(documents_router, prefix="/api")
app.include_router(parse_review_router, prefix="/api")
app.include_router(chunks_router, prefix="/api")
app.include_router(metadata_router, prefix="/api")
app.include_router(structured_content_router, prefix="/api")
app.include_router(ingest_router, prefix="/api")
app.include_router(element_overrides_router, prefix="/api")
app.include_router(element_overrides_page_router, prefix="/api")
app.include_router(correction_rules_router, prefix="/api")
app.include_router(vlm_doc_router, prefix="/api")
app.include_router(vlm_global_router, prefix="/api")
app.include_router(llm_curator_router, prefix="/api")
