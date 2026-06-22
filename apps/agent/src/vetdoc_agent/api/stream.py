"""Sprint 4: SSE streaming endpoint for the chat UI.

POST /api/agent/query/stream
  body: {query, session_id?, output_language?}
  → text/event-stream with events:

      event: meta            data: {output_language, query_language, species_hint, ...}
      event: retrieved       data: {count, master_pulls, chunks: [...]}
      event: refusal         data: {reason, message}     (terminal — END follows)
      event: token           data: {text: "..."}         (one per Bedrock delta)
      event: citations       data: {citations: [...], grounding: {...}}
      event: done            data: {llm_meta: {...}, latency_ms: N}

This bypasses the compiled LangGraph (which does sync invoke) because
LangGraph's `astream_events` doesn't surface boto3 ConverseStream
deltas without rewiring generate_node onto `langchain_aws.ChatBedrock`.
We reuse the SAME building blocks (preprocess, retrieve, validate)
to keep behavior identical between sync and stream paths.

The sync `/query` endpoint (Sprint 3) stays for tests and curl debugging.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import AsyncGenerator

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from vetdoc_agent.application.history import load_recent_turns
from vetdoc_agent.application.log_query import safe_record
from vetdoc_agent.config import get_settings
from vetdoc_agent.core import citation as citation_mod
from vetdoc_agent.core import llm_client
from vetdoc_agent.core.grounded_check import (
    detect_llm_refusal,
    detect_llm_species_refusal,
    is_grounded_refusal,
)
from vetdoc_agent.core.language import (
    decide_output_language,
    detect_query_language,
)
from vetdoc_agent.core.preprocess import (
    MAX_TOKENS_BY_INTENT,
    RETRIEVAL_CONFIG_BY_INTENT,
    check_for_missing_context,
    detect_query_intent,
    extract_filter_hints,
)
from vetdoc_agent.core.prompt import build_system_prompt
from vetdoc_agent.core.refusal import (
    check_confidence,
    contraindication_note,
    low_confidence_banner,
    refusal_clarify,
    refusal_grounded,
    refusal_no_data,
    refusal_no_species,
)
from vetdoc_agent.core.safety_rules import detect_toxicity_warnings
from vetdoc_agent.core.graph_retriever import retrieve_graph
from vetdoc_agent.core.hybrid_ranker import merge_chunks
from vetdoc_agent.core.retriever import retrieve
from vetdoc_agent.infrastructure.db.session import get_sessionmaker
from vetdoc_agent.infrastructure.neo4j_client import build_client_from_settings
from vetdoc_agent.schemas.query import QueryRequest

logger = logging.getLogger(__name__)
router = APIRouter(tags=["query"])


def _sse(event: str, data: dict) -> str:
    """Format one SSE message. JSON encoding uses ensure_ascii=False so
    UA/RU strings stay readable in browser DevTools."""
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


async def _run_stream(req: QueryRequest) -> AsyncGenerator[str, None]:
    """Pipeline-as-generator. Each `yield` is one SSE message.

    Sprint 5: accumulates a `log` state dict and persists it in a
    `finally` block so that early returns (refusals) AND mid-stream
    cancellations (user closes the tab) both produce a row in
    `agent_queries`. Persistence errors are swallowed inside
    `safe_record` — losing a log line is preferable to surfacing 500.
    """
    t0 = time.perf_counter()

    # Accumulator for the eventual agent_queries INSERT (see finally).
    log: dict = {
        "query_lang": "",
        "output_lang": "uk",
        "filter_hints": None,
        "retrieved": [],
        "response_text": None,
        "citations": None,
        "refused": False,
        "refusal_reason": None,
        "llm_meta": None,
    }
    # Sprint 6: resolve session_id upfront so we can echo it back in the
    # `meta` event. The frontend uses this on first turn to persist the
    # conversation thread; subsequent turns reuse the same id.
    sessionmaker = get_sessionmaker()
    resolved_session_id = req.session_id
    if resolved_session_id is None:
        try:
            from vetdoc_agent.application.log_query import ensure_session as _ensure
            async with sessionmaker() as db:
                resolved_session_id = await _ensure(db, None)
                await db.commit()
        except Exception:
            logger.exception("ensure_session failed; falling back to ephemeral id")
            resolved_session_id = None

    try:
        # ── 1. Preprocess (sync) ───────────────────────────────────────────
        query_lang = detect_query_language(req.query)
        output_lang = decide_output_language(query_lang, override=req.output_language)
        hints = extract_filter_hints(req.query)
        needs_clarify = check_for_missing_context(req.query, hints)
        # Sprint 7 Fix B: pick retrieval depth/diversity based on intent.
        intent = detect_query_intent(req.query)
        retr_cfg = RETRIEVAL_CONFIG_BY_INTENT[intent]

        log["query_lang"] = query_lang
        log["output_lang"] = output_lang
        log["filter_hints"] = {
            "species": hints.species,
            "drug_terms": list(hints.drug_terms),
            "intent": intent,
        }

        # ── 1a. Load history early (Sprint 6) ──────────────────────────────
        # Follow-up turns ("a kakaya dozirovka?") look context-less on
        # their own but inherit species/drug from prior turns. Suppress
        # the clarify refusal when history is non-empty so the LLM gets
        # a chance to use the conversation context.
        async with sessionmaker() as session_db:
            history = await load_recent_turns(session_db, resolved_session_id)

        is_followup = bool(history)
        if needs_clarify and is_followup:
            logger.info(
                "clarify refusal suppressed — multi-turn history "
                "(%d prior turns)", len(history) // 2,
            )
            needs_clarify = False

        # Phase 3 Sprint 4 — pick retrieval strategy. Mirrors the LangGraph
        # routing matrix in graph/edges.py::after_preprocess.
        if req.retrieval_mode == "vector":
            _planned_strategy = "vector"
        elif req.retrieval_mode == "graph":
            _planned_strategy = "graph"
        elif req.retrieval_mode == "hybrid":
            _planned_strategy = "hybrid"
        elif intent in {"multi_hop", "list"}:
            _planned_strategy = "hybrid"
        elif hints.condition_terms and (hints.species or hints.drug_terms):
            # Condition anchor + a second anchor → graph has its ≥2 anchors.
            # Hybrid keeps the vector arm so this can't regress recall.
            _planned_strategy = "hybrid"
        else:
            _planned_strategy = "vector"
        yield _sse("meta", {
            "query_language": query_lang,
            "output_language": output_lang,
            "species_hint": hints.species,
            "drug_terms": hints.drug_terms,
            "condition_terms": hints.condition_terms,
            "needs_clarification": needs_clarify,
            "session_id": str(resolved_session_id) if resolved_session_id else None,
            "history_turns": len(history) // 2,
            "intent": intent,
            "retrieval_mode": req.retrieval_mode,
            "retrieval_strategy": _planned_strategy,
        })

        # ── 1b. Refusal: clarify short-circuit (first turn only) ───────────
        if needs_clarify:
            msg = refusal_clarify(output_lang)
            log["refused"] = True
            log["refusal_reason"] = "clarify"
            log["response_text"] = msg
            yield _sse("refusal", {"reason": "clarify", "message": msg})
            yield _sse("done", {
                "refused": True, "refusal_reason": "clarify",
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "llm_meta": None,
            })
            return

        # ── 2. Retrieve — vector | graph | hybrid (Sprint 4) ───────────────
        retrieval_strategy = _planned_strategy

        async def _vector_pull():
            async with sessionmaker() as session:
                return await retrieve(
                    req.query,
                    session=session,
                    species=hints.species,
                    k=int(retr_cfg["k"]),
                    fetch_k=int(retr_cfg["fetch_k"]),
                    lambda_mult=float(retr_cfg["lambda_mult"]),
                    two_pass_top_k=int(retr_cfg.get("two_pass_top_k", 0)),
                    coalesce_pages_min_hits=int(retr_cfg.get("coalesce_pages_min_hits", 0)),
                )

        async def _graph_pull():
            # Lazy-open the Neo4j driver per request — stream endpoint
            # doesn't have access to lifespan state. Acceptable cost
            # (~10ms) for streaming; the LangGraph /query path uses the
            # lifespan client through configurable.
            neo4j = build_client_from_settings()
            await neo4j.connect()
            try:
                g_chunks, g_report = await retrieve_graph(
                    req.query,
                    neo4j=neo4j,
                    intent=intent,
                    species_hint=hints.species,
                    drug_hints=list(hints.drug_terms),
                    condition_hints=list(hints.condition_terms),
                    limit=30,
                )
                return g_chunks, g_report
            finally:
                await neo4j.close()

        def _chunk_dict(c):
            return {
                "chunk_id": c.chunk_id,
                "document": c.document,
                "metadata": c.metadata,
                "distance": c.distance,
                "pulled_as_master": c.pulled_as_master,
                "triggered_by_child": c.triggered_by_child,
            }

        if retrieval_strategy == "graph":
            graph_chunks, graph_report = await _graph_pull()
            chunks = graph_chunks
            log["graph_meta"] = graph_report.as_log()
        elif retrieval_strategy == "hybrid":
            # Parallel fan-out — same pattern as graph/nodes/hybrid_merge.py
            # but inlined for the SSE pipeline. Both arms must be graceful;
            # if one fails the other still produces a usable result.
            vector_task = asyncio.create_task(_vector_pull())
            graph_task = asyncio.create_task(_graph_pull())
            vec_result_chunks: list = []
            g_result_chunks = []
            g_report = None
            try:
                vec_result_chunks = await vector_task
            except Exception as exc:  # noqa: BLE001
                logger.warning("hybrid vector arm failed: %s", exc)
            try:
                g_result_chunks, g_report = await graph_task
            except Exception as exc:  # noqa: BLE001
                logger.warning("hybrid graph arm failed: %s", exc)
            merged_dicts, source_map, hybrid_report = merge_chunks(
                [_chunk_dict(c) for c in vec_result_chunks],
                [_chunk_dict(c) for c in g_result_chunks],
            )
            # Rehydrate into RetrievedChunk-shaped objects for the rest of
            # the pipeline (it expects .chunk_id / .document / .metadata).
            from vetdoc_agent.core.retriever import RetrievedChunk
            chunks = [
                RetrievedChunk(
                    chunk_id=d["chunk_id"],
                    document=d["document"],
                    metadata=d["metadata"],
                    distance=d.get("distance"),
                    pulled_as_master=d.get("pulled_as_master", False),
                    triggered_by_child=d.get("triggered_by_child"),
                )
                for d in merged_dicts
            ]
            log["graph_meta"] = g_report.as_log() if g_report else None
            log["hybrid_meta"] = hybrid_report.as_log()
        else:
            chunks = await _vector_pull()

        # Sprint 5 defence-demo: per-chunk metadata payload includes the
        # `source` attribution (vector | graph | both) from hybrid merge
        # AND the Phase 4 lifecycle hooks (published_year / edition /
        # authority_level) so the Trace UI can show how each phase
        # contributed.
        # Lifecycle hooks live in `documents` (Phase 4 prep migration
        # 0009); Chroma payload predates them. Pull in one batch SQL.
        from sqlalchemy import select as _sa_select
        from vetdoc.infrastructure.db.models import DocumentORM as _DocORM
        doc_ids = list({(c.metadata or {}).get("document_id") for c in chunks if (c.metadata or {}).get("document_id")})
        lifecycle_by_doc: dict[str, dict] = {}
        if doc_ids:
            try:
                async with sessionmaker() as _lc_session:
                    _res = await _lc_session.execute(
                        _sa_select(_DocORM.id, _DocORM.published_year, _DocORM.edition, _DocORM.authority_level)
                        .where(_DocORM.id.in_(doc_ids))
                    )
                    for row in _res.all():
                        lifecycle_by_doc[str(row[0])] = {
                            "published_year": row[1],
                            "edition": row[2],
                            "authority_level": row[3],
                        }
            except Exception as exc:  # noqa: BLE001
                logger.warning("lifecycle lookup failed (non-fatal): %s", exc)

        def _lifecycle_for(meta: dict) -> dict:
            doc_id = (meta or {}).get("document_id")
            return lifecycle_by_doc.get(str(doc_id), {}) if doc_id else {}

        log["retrieved"] = [
            {
                "chunk_id": c.chunk_id,
                "content_type": (c.metadata or {}).get("content_type"),
                "page_start": (c.metadata or {}).get("page_start"),
                "page_end": (c.metadata or {}).get("page_end"),
                "heading_path": (c.metadata or {}).get("heading_path"),
                "document_title": (c.metadata or {}).get("document_title"),
                "document_id": (c.metadata or {}).get("document_id"),
                "distance": c.distance,
                "pulled_as_master": c.pulled_as_master,
                "triggered_by_child": c.triggered_by_child,
                "structured_content_role": (c.metadata or {}).get(
                    "structured_content_role",
                ),
                # Phase 3 attribution — set by hybrid_merge ranker.
                "source": (c.metadata or {}).get("source"),
                "hybrid_score": (c.metadata or {}).get("hybrid_score"),
                "hybrid_score_v": (c.metadata or {}).get("hybrid_score_v"),
                "hybrid_score_g": (c.metadata or {}).get("hybrid_score_g"),
                "graph_anchor_hits": (c.metadata or {}).get("graph_anchor_hits"),
                "graph_rel_types": (c.metadata or {}).get("graph_rel_types"),
                # Phase 4 lifecycle hooks (FR-8) — pulled from documents
                # via batch SQL above (Chroma payload predates the
                # 0009_corpus_lifecycle_hooks migration so we read fresh).
                "published_year": _lifecycle_for(c.metadata or {}).get("published_year")
                                  or (c.metadata or {}).get("published_year"),
                "edition": _lifecycle_for(c.metadata or {}).get("edition")
                           or (c.metadata or {}).get("edition"),
                "authority_level": _lifecycle_for(c.metadata or {}).get("authority_level")
                                   or (c.metadata or {}).get("authority_level"),
            }
            for c in chunks
        ]

        yield _sse("retrieved", {
            "count": len(chunks),
            "master_pulls": sum(1 for c in chunks if c.pulled_as_master),
            # Sprint 5 defence-demo blocks — surface graph + hybrid audit
            # so the Trace UI can show what Phase 3 added.
            "graph_meta": log.get("graph_meta"),
            "hybrid_meta": log.get("hybrid_meta"),
            "chunks": [
                {
                    **log["retrieved"][i],
                    "text_preview": (c.document or "")[:200],
                }
                for i, c in enumerate(chunks)
            ],
        })

        # ── 2a. Refusal: zero chunks ───────────────────────────────────────
        if not chunks:
            if hints.species:
                msg = refusal_no_species(output_lang, species=hints.species)
                reason = "no_species"
            else:
                msg = refusal_no_data(output_lang)
                reason = "no_data"
            log["refused"] = True
            log["refusal_reason"] = reason
            log["response_text"] = msg
            yield _sse("refusal", {"reason": reason, "message": msg})
            yield _sse("done", {
                "refused": True, "refusal_reason": reason,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "llm_meta": None,
            })
            return

        # ── 2b. Safety warnings + low-confidence banner (Invariant №8) ─────
        # The sync/graph path applies these in validate_node; the streaming
        # path must too, or the chat UI silently drops the red toxicity
        # warning for combos like ibuprofen+cat / ivermectin+Collie /
        # xylitol+dog. Both depend only on the query + retrieved chunks.
        settings = get_settings()
        toxicity_warnings = detect_toxicity_warnings(
            req.query, species=hints.species, language=output_lang,
        )
        toxicity_prefix = (
            "\n\n".join(toxicity_warnings) + "\n\n---\n\n" if toxicity_warnings else ""
        )

        # ── 2c. Toxic combo → SAFETY ANSWER, skip generation entirely ──────
        # A toxicity warning means "do NOT use this combination" (ibuprofen+
        # cat, xylitol+dog, ivermectin+Collie-breed — the rules only fire on
        # the dangerous case). The safe, coherent answer is the warning + a
        # decline-to-dose note — NEVER a dose the operator might misapply.
        #
        # Previously we let the model generate here, which produced an
        # incoherent, dangerous reply for ivermectin+Collie: "contraindicated
        # for Collies" AND then the GENERAL-dog dose (6–12 µg/kg) "for
        # reference" — a confused operator could apply it to the Collie. The
        # answer is fully determined by the safety rule, so we skip the LLM:
        # cheaper, lower latency, and no dangerous dose is ever generated.
        if toxicity_warnings:
            safety_msg = f"{toxicity_prefix}{contraindication_note(output_lang)}"
            log["refused"] = False
            log["refusal_reason"] = None
            log["response_text"] = safety_msg
            log["toxicity_warnings_triggered"] = [w[:80] for w in toxicity_warnings]
            yield _sse("token", {"text": safety_msg})
            yield _sse("done", {
                "refused": False, "refusal_reason": None,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "llm_meta": None,
            })
            return

        low_confidence = check_confidence(
            log["retrieved"], threshold=settings.agent_confidence_warn_threshold,
        )
        banner_prefix = (
            low_confidence_banner(output_lang) + "\n\n" if low_confidence else ""
        )
        # Stream the low-confidence banner first (non-toxic path only). NOT
        # part of the model output, so it is kept separate from `accumulated`
        # (refusal/citation logic must run on the model text only).
        if banner_prefix:
            yield _sse("token", {"text": banner_prefix})

        # ── 3. Generate (Bedrock ConverseStream) ───────────────────────────
        prompt = build_system_prompt(
            query=req.query, chunks=chunks,
            output_language=output_lang, history=history,
        )

        # Bedrock ConverseStream is BLOCKING on the boto3 side. Wrap each
        # iteration via run_in_executor so we don't block the FastAPI event
        # loop while waiting between deltas.
        loop = asyncio.get_running_loop()
        accumulated: list[str] = []
        final_done: dict = {}

        def _gen_stream():
            return llm_client.stream(
                system_prompt=prompt, user_message=req.query,
                max_tokens=MAX_TOKENS_BY_INTENT.get(intent),
            )

        gen = await loop.run_in_executor(None, _gen_stream)

        def _next(g):
            try:
                return next(g)
            except StopIteration:
                return None

        while True:
            ev = await loop.run_in_executor(None, _next, gen)
            if ev is None:
                break
            if ev["type"] == "delta":
                accumulated.append(ev["text"])
                yield _sse("token", {"text": ev["text"]})
            elif ev["type"] == "done":
                final_done = ev

        full_text = "".join(accumulated)
        llm_meta = {
            "model_id": final_done.get("model_id"),
            "input_tokens": final_done.get("usage", {}).get("input_tokens", 0),
            "output_tokens": final_done.get("usage", {}).get("output_tokens", 0),
            "cost_usd": final_done.get("cost_usd", 0.0),
            "latency_seconds": final_done.get("latency_seconds", 0.0),
            "stop_reason": final_done.get("stop_reason", "unknown"),
            "is_truncated": final_done.get("stop_reason") == "max_tokens",
        }
        log["llm_meta"] = llm_meta
        log["response_text"] = full_text

        # ── 4. Validate (citations + grounding + LLM refusal detection) ────
        citations = citation_mod.extract_citations(full_text)
        citation_mod.validate_grounding(citations, chunks)
        grounding = citation_mod.grounding_summary(citations)
        cites_dicts = citation_mod.to_dicts(citations)
        log["citations"] = cites_dicts or None

        llm_refused = detect_llm_refusal(full_text)
        # Experiment fix (grounding-false-refusal) — refuse only on a TOTAL
        # grounding failure, never on a partial one.
        #
        # History (kept for context):
        #   * Sprint 3: "any ungrounded citation → refuse".
        #   * Sprint 7 round 3: relaxed to "≥50% ungrounded → refuse", and
        #     stopped auto-refusing when a long answer carried 0 citations.
        #
        # The ≥50% rule still produced NONDETERMINISTIC false refusals. On
        # identical input (same query, byte-for-byte identical retrieved
        # chunk set) the model — at temperature, and primed by prior-turn
        # citations injected via the history block — sometimes appends
        # citations to documents/pages NOT in this query's retrieval. A real
        # answer that grounds `[дерматомікози, 2.3, p.11]` but also emits
        # `[worm control, p.8]` (a doc absent from THIS retrieval) crossed the
        # 50% line and got its whole multi-hundred-token body replaced with
        # "Інформація відсутня" — even though the same question answered fine
        # one turn earlier. That coin-flip is exactly what the demo surfaced.
        #
        # New policy: refuse ONLY when the model itself refused, OR it emitted
        # citations of which NOT ONE grounds (pure hallucination, INV-3). A
        # mix of grounded + ungrounded citations keeps the answer; we surface
        # only the grounded citations so the operator never sees a fabricated
        # reference.
        # ── Cross-species handling (legal-safety) ──────────────────────────
        # When the user names a species absent from the corpus, the model must
        # refuse, not substitute another species' doses. That is enforced by
        # prompt rule #2 (the model emits "У базі немає даних для виду X") and
        # by the fact that ANY refusal replaces the model text with a template
        # below — so a stray dump never reaches the operator.
        #
        # A foreign-species *mention* is deliberately NOT used as a signal
        # here: a legitimate answer references other species incidentally
        # ("core vaccines for dogs … unlike in cats …"), and a refusal often
        # explains "the fragments cover dogs and cats but not X". Treating
        # those as a leak previously (a) refused good answers nondeterministi-
        # cally and (b) mislabelled a plain no-data refusal as no_species
        # ("немає даних для виду «dog»" for a xylitol question). So routing to
        # no_species relies ONLY on the model's explicit species refusal.
        if is_grounded_refusal(grounding, llm_refused=llm_refused):
            # (Toxic-combo queries already returned a safety answer at 2c and
            # never reach here.) A species-coverage refusal (model explicitly
            # said "no data for species X") gets the no_species copy; everything
            # else the generic no-answer copy. Either way the model text is
            # DISCARDED.
            is_species_case = (
                bool(hints.species)
                and llm_refused
                and detect_llm_species_refusal(full_text)
            )
            if is_species_case:
                reason = "no_species"
                msg = refusal_no_species(output_lang, species=hints.species)
            else:
                reason = "grounded"
                # Override the streamed text with the canonical refusal —
                # frontend reading the stream needs to replace the bubble.
                msg = refusal_grounded(output_lang)
            log["refused"] = True
            log["refusal_reason"] = reason
            log["response_text"] = msg
            yield _sse("refusal", {"reason": reason, "message": msg})
            yield _sse("done", {
                "refused": True, "refusal_reason": reason,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "llm_meta": llm_meta,
            })
            return

        # Accepted answer: log what the user actually saw — the streamed
        # low-confidence banner + model text (the banner was streamed as a
        # leading token above; toxic-combo answers never reach this path).
        log["response_text"] = f"{banner_prefix}{full_text}"
        log["low_confidence"] = low_confidence
        if toxicity_warnings:
            log["toxicity_warnings_triggered"] = [w[:80] for w in toxicity_warnings]

        # Show only grounded citations — drop any ungrounded extras the model
        # appended so the UI never renders a reference we can't back up. The
        # full set (incl. ungrounded) stays in log["citations"] for audit.
        grounded_cites_dicts = [c for c in cites_dicts if c.get("matched_chunk_id")]
        yield _sse("citations", {
            "citations": grounded_cites_dicts or cites_dicts,
            "grounding": grounding,
        })
        yield _sse("done", {
            "refused": False, "refusal_reason": None,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "llm_meta": llm_meta,
        })

    finally:
        # Persist EVERY run — refusal, success, or cancellation. Errors
        # swallowed by safe_record (already-closed stream can't surface).
        # Reuse resolved_session_id (Sprint 6) so the agent_queries row is
        # FK-linked to the session echoed in the `meta` event.
        latency_ms = int((time.perf_counter() - t0) * 1000)
        await safe_record(
            session_factory=sessionmaker,
            session_id=resolved_session_id,
            query_text=req.query,
            query_lang=log["query_lang"] or "",
            output_lang=log["output_lang"],
            filter_hints=log["filter_hints"],
            retrieved=log["retrieved"],
            response_text=log["response_text"],
            citations=log["citations"],
            refused=log["refused"],
            refusal_reason=log["refusal_reason"],
            llm_meta=log["llm_meta"],
            latency_ms=latency_ms,
        )


@router.post("/query/stream")
async def query_stream(req: QueryRequest):
    """Server-Sent Events streaming variant of /query.

    Returns text/event-stream. Frontend consumes via fetch + ReadableStream
    (NOT EventSource — EventSource is GET-only; we POST a JSON body).
    """
    return StreamingResponse(
        _run_stream(req),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",   # disable proxy buffering (nginx)
        },
    )
