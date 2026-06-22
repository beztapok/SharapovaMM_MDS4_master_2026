"""Sprint 3 query endpoint — invokes the compiled LangGraph.

POST /api/agent/query
  body: {query, session_id?, output_language?}
  → {answer, citations, refused, refusal_reason, retrieved, ...}

Replaces the Sprint-2 sequential pipeline with a `graph.ainvoke(state)`
call. The graph itself owns retrieval, generation, validation, and
refusal short-circuits — this endpoint just shapes the response.

Sprint 4 will switch this to `astream_events` for SSE; the response
schema stays as the FINAL event.
"""

from __future__ import annotations

import logging
import time
import uuid

from fastapi import APIRouter, Request

from vetdoc_agent.application.history import load_recent_turns
from vetdoc_agent.application.log_query import ensure_session, safe_record
from vetdoc_agent.graph.builder import get_compiled_graph
from vetdoc_agent.infrastructure.db.session import get_sessionmaker
from vetdoc_agent.schemas.query import (
    CitationOut,
    LLMMeta,
    QueryRequest,
    QueryResponse,
    RetrievedChunkOut,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["query"])


@router.post("/query", response_model=QueryResponse)
async def query(req: QueryRequest, request: Request) -> QueryResponse:
    """End-to-end query via the compiled LangGraph (Sprint 3 + Sprint 6 memory)."""
    t0 = time.perf_counter()

    # Prefer the lifespan-compiled graph (with PostgresSaver). Tests / curl
    # without an app.state.graph fall back to the stateless singleton —
    # the latter is used by unit tests that don't go through lifespan.
    graph = getattr(request.app.state, "graph", None) or get_compiled_graph()
    has_checkpointer = getattr(request.app.state, "checkpointer", None) is not None

    sessionmaker = get_sessionmaker()
    resolved_session_id = req.session_id
    history: list[dict] = []
    async with sessionmaker() as db:
        # Sprint 6: when the graph has a checkpointer attached, ainvoke()
        # requires a thread_id config — so ensure a session UUID exists
        # even when the caller didn't supply one.
        if has_checkpointer or req.session_id is not None:
            resolved_session_id = await ensure_session(db, req.session_id)
            await db.commit()
        history = await load_recent_turns(db, resolved_session_id)

    initial_state = {
        "query": req.query,
        "session_id": str(resolved_session_id) if resolved_session_id else "",
        "history": history,
        "output_language_override": req.output_language,
        "retrieval_mode": req.retrieval_mode,
    }
    # Phase 3 Sprint 3 — thread the lifespan-managed Neo4j client through
    # config so the graph_retrieve node can use it without touching state
    # (PostgresSaver serialises state to JSON; a driver handle would break that).
    configurable: dict = {}
    if resolved_session_id is not None:
        configurable["thread_id"] = str(resolved_session_id)
    neo4j_client = getattr(request.app.state, "neo4j", None)
    if neo4j_client is not None:
        configurable["neo4j_client"] = neo4j_client
    config = {"configurable": configurable} if configurable else None
    final_state = await graph.ainvoke(initial_state, config=config)

    latency_ms = int((time.perf_counter() - t0) * 1000)

    # ── Shape response from state ─────────────────────────────────────────
    chunks_state = final_state.get("chunks") or []
    retrieved_out = [
        RetrievedChunkOut(
            chunk_id=c["chunk_id"],
            content_type=(c.get("metadata") or {}).get("content_type"),
            page_start=(c.get("metadata") or {}).get("page_start"),
            page_end=(c.get("metadata") or {}).get("page_end"),
            heading_path=(c.get("metadata") or {}).get("heading_path"),
            document_title=(c.get("metadata") or {}).get("document_title"),
            distance=c.get("distance"),
            pulled_as_master=c.get("pulled_as_master", False),
            triggered_by_child=c.get("triggered_by_child"),
            text_preview=(c.get("document") or "")[:200],
        )
        for c in chunks_state
    ]

    citations_out = [
        CitationOut(
            raw=c["raw"],
            document_title=c["document_title"],
            heading_path=c.get("heading_path"),
            page_start=c["page_start"],
            page_end=c["page_end"],
            matched_chunk_id=c.get("matched_chunk_id"),
            resolved_to_master=c.get("resolved_to_master", False),
        )
        for c in (final_state.get("citations") or [])
    ]

    llm_meta_state = final_state.get("llm_meta")
    llm_meta_out = LLMMeta(**llm_meta_state) if llm_meta_state else None

    retrieval_meta = dict(final_state.get("retrieval_meta") or {})
    retrieval_meta["query_language"] = final_state.get("query_language")
    retrieval_meta["latency_ms"] = latency_ms
    retrieval_meta["needs_clarification"] = final_state.get(
        "needs_clarification", False,
    )

    # ── Persist to agent_queries (Sprint 5 FR-7) ─────────────────────────
    # Compact retrieved-trace projection — full text would bloat the JSONB.
    retrieved_log = [
        {
            "chunk_id": c["chunk_id"],
            "content_type": (c.get("metadata") or {}).get("content_type"),
            "page_start": (c.get("metadata") or {}).get("page_start"),
            "page_end": (c.get("metadata") or {}).get("page_end"),
            "heading_path": (c.get("metadata") or {}).get("heading_path"),
            "document_title": (c.get("metadata") or {}).get("document_title"),
            "document_id": (c.get("metadata") or {}).get("document_id"),
            "distance": c.get("distance"),
            "pulled_as_master": c.get("pulled_as_master", False),
            "triggered_by_child": c.get("triggered_by_child"),
            "structured_content_role": (c.get("metadata") or {}).get(
                "structured_content_role",
            ),
        }
        for c in chunks_state
    ]
    await safe_record(
        session_factory=sessionmaker,
        session_id=resolved_session_id,
        query_text=req.query,
        query_lang=final_state.get("query_language") or "",
        output_lang=final_state["output_language"],
        filter_hints=final_state.get("filter_hints"),
        retrieved=retrieved_log,
        response_text=final_state.get("response_text") or None,
        citations=[c.model_dump(mode="json") for c in citations_out] or None,
        refused=bool(final_state.get("refused", False)),
        refusal_reason=final_state.get("refusal_reason"),
        llm_meta=llm_meta_state,
        latency_ms=latency_ms,
    )
    final_session_id = resolved_session_id or uuid.uuid4()

    return QueryResponse(
        sprint="6",
        query=req.query,
        session_id=final_session_id,
        output_language=final_state["output_language"],
        answer=final_state.get("response_text", ""),
        refused=final_state.get("refused", False),
        refusal_reason=final_state.get("refusal_reason"),
        retrieved=retrieved_out,
        citations=citations_out,
        grounding=final_state.get("grounding") or {
            "citation_count": 0, "grounded_count": 0,
            "ungrounded_count": 0, "child_to_master_resolutions": 0,
            "all_grounded": False,
        },
        retrieval_meta=retrieval_meta,
        llm_meta=llm_meta_out,
    )
