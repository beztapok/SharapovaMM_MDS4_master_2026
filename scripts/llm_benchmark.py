"""LLM benchmark for Phase 2 RAG: 10 queries × 8 Bedrock models.

Closes spec.md §6 Q2 (LLM choice) with empirical data instead of decree.

Mimics the planned Phase 2 retrieval-and-generate pipeline:
  1. Embed query via the same multilingual-e5-large used in indexing.
  2. MMR retrieval from vetdoc_staging (k=10, fetch_k=25, lambda=0.5).
  3. Hierarchy-aware re-rank: for chunks with structured_content_role=child,
     also pull master via parent_chunk_id.
  4. Build prompt (same template across models — fair comparison).
  5. Invoke each model via Bedrock Converse API.
  6. Score: tokens, cost, latency, citation regex compliance, refusal
     keyword detection.

Outputs:
  scripts/llm_benchmark_results.jsonl  — per (query, model) row, full payload
  scripts/llm_benchmark_summary.md     — aggregate markdown report

Usage (from repo root):
  docker compose exec worker-parsing uv run python /app/../scripts/llm_benchmark.py
  # or:
  cd apps/backend && uv run python ../../scripts/llm_benchmark.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config as BotoConfig
from sqlalchemy import create_engine, text as sql_text

# ── Setup ─────────────────────────────────────────────────────────────────────

REPO_ROOT = Path(__file__).resolve().parent.parent
QUERIES_PATH = REPO_ROOT / "scripts" / "llm_benchmark_queries.jsonl"
RESULTS_JSONL = REPO_ROOT / "scripts" / "llm_benchmark_results.jsonl"
RESULTS_MD = REPO_ROOT / "scripts" / "llm_benchmark_summary.md"

# Bedrock model catalog. Pricing as of 2026-05-17 (verify via AWS pricing page).
# Cost in $ per 1M tokens. ON_DEMAND models only; Anthropic uses INFERENCE_PROFILE
# with us. prefix.
MODELS: list[dict] = [
    {
        "id": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
        "label": "Haiku 4.5",
        "input_price_per_1m": 0.25,
        "output_price_per_1m": 1.25,
    },
    {
        "id": "amazon.nova-lite-v1:0",
        "label": "Nova Lite",
        "input_price_per_1m": 0.06,
        "output_price_per_1m": 0.24,
    },
    {
        "id": "amazon.nova-micro-v1:0",
        "label": "Nova Micro",
        "input_price_per_1m": 0.035,
        "output_price_per_1m": 0.14,
    },
    {
        "id": "google.gemma-3-27b-it",
        "label": "Gemma 3 27B",
        "input_price_per_1m": 0.50,   # ~estimate, verify
        "output_price_per_1m": 1.00,
    },
    {
        "id": "mistral.mistral-small-2402-v1:0",
        "label": "Mistral Small",
        "input_price_per_1m": 1.00,   # ~estimate
        "output_price_per_1m": 3.00,
    },
    {
        "id": "openai.gpt-oss-20b-1:0",
        "label": "GPT-OSS 20B",
        "input_price_per_1m": 0.10,   # ~estimate
        "output_price_per_1m": 0.40,
    },
    {
        "id": "openai.gpt-oss-120b-1:0",
        "label": "GPT-OSS 120B",
        "input_price_per_1m": 0.60,   # ~estimate
        "output_price_per_1m": 1.80,
    },
    {
        "id": "qwen.qwen3-vl-235b-a22b",
        "label": "Qwen3 235B (VL)",
        "input_price_per_1m": 1.50,   # ~estimate
        "output_price_per_1m": 6.00,
    },
]

RETRIEVAL_K = 10
RETRIEVAL_FETCH_K = 25
RETRIEVAL_LAMBDA = 0.5
MAX_OUTPUT_TOKENS = 1024


# ── Prompt template (kept identical across models for fairness) ──────────────

SYSTEM_PROMPT = """You are a call-center assistant for a veterinary clinic. Answer ONLY based on the provided knowledge base fragments.

HARD RULES:
1. **No guessing.** If the fragments don't contain the answer, say "Інформація відсутня у завантажених джерелах" (when answering in UA) or "Information not available in the loaded sources" (when answering in EN). DO NOT generate facts not in the fragments.
2. **No cross-species interpolation.** If the user asks about species X but fragments only cover species Y, explicitly refuse. DO NOT carry doses across species.
3. **Ignore document-internal pointers.** Inside fragments you may see (Figure 5), (Table 2A), (see Chapter 7). These are book navigation markers — you cannot see those figures/tables. NEVER say "see Table 5" to the user. Answer from the surrounding prose.
4. **Cite every claim.** Format: [Title, Section, p.X-Y]. Multiple claims from different sources → multiple citations. Citations stay in the original language of the source — do NOT translate document titles.
5. **No diagnosis.** End every answer in UA with: "Остаточний діагноз — ветеринарний лікар." In EN: "Final diagnosis is up to the veterinarian."

**OUTPUT LANGUAGE — STRICT:** You MUST answer in {language_full} ONLY, even if the user's question was in a different language (Russian, Polish, German, etc.). The clinic operator expects responses ONLY in Ukrainian or English. Cited document titles stay in their original language.

Knowledge base fragments (content stays in original source language):
{chunks_block}"""


def build_chunks_block(chunks: list[dict]) -> str:
    """Render retrieved chunks in a fair-comparison format."""
    parts = []
    for i, c in enumerate(chunks, 1):
        meta = c.get("metadata", {})
        hp = meta.get("heading_path", "") or ""
        title = meta.get("document_title", "") or "Unknown"
        page_start = meta.get("page_start", "?")
        page_end = meta.get("page_end", "?")
        ctype = meta.get("content_type", "text")
        role = meta.get("structured_content_role", "")
        role_tag = f" [{role}]" if role else ""
        parts.append(
            f"--- Chunk {i}{role_tag} (Source: [{title}, {hp}, p.{page_start}-{page_end}]) ---\n"
            f"Content type: {ctype}\n"
            f"{c.get('document', '')}\n"
        )
    return "\n".join(parts)


# ── Retrieval (live MMR + hierarchy re-rank) ─────────────────────────────────

def get_chroma_client():
    import chromadb
    return chromadb.HttpClient(
        host=os.environ.get("CHROMA_HOST", "chromadb"),
        port=int(os.environ.get("CHROMA_PORT", "8000")),
    )


def get_e5_encoder():
    """Reuse the e5-large encoder from Phase 1."""
    from vetdoc.infrastructure.embedding.e5_encoder import get_encoder
    return get_encoder()


def get_db_engine():
    db_url = os.environ["DATABASE_URL_SYNC"]
    return create_engine(db_url)


def retrieve(
    query: str,
    collection,
    encoder,
    db_engine,
    *,
    k: int = RETRIEVAL_K,
    fetch_k: int = RETRIEVAL_FETCH_K,
    lambda_mult: float = RETRIEVAL_LAMBDA,
) -> list[dict]:
    """MMR retrieval + hierarchy-aware re-rank.

    Returns list of {document, metadata, distance, id}.
    """
    # Embed query (e5 family: "query: <text>" prefix)
    embeddings = encoder.encode([f"query: {query}"])
    query_emb = embeddings[0].tolist()

    # Chroma doesn't have built-in MMR yet — pull fetch_k then re-rank
    # locally using cosine similarity diversity.
    raw = collection.query(
        query_embeddings=[query_emb],
        n_results=fetch_k,
        where={"validation_status": "approved"},
        include=["documents", "metadatas", "distances", "embeddings"],
    )

    candidates = []
    for doc, meta, dist, emb, id_ in zip(
        raw["documents"][0],
        raw["metadatas"][0],
        raw["distances"][0],
        raw["embeddings"][0],
        raw["ids"][0],
    ):
        candidates.append({
            "document": doc,
            "metadata": meta,
            "distance": dist,
            "embedding": emb,
            "id": id_,
        })

    # MMR re-rank
    import numpy as np
    q_emb = np.array(query_emb)
    selected = []
    remaining = candidates[:]
    while remaining and len(selected) < k:
        if not selected:
            # First pick: most similar to query
            best_idx = 0
            best_score = float("inf")
            for i, c in enumerate(remaining):
                if c["distance"] < best_score:
                    best_score = c["distance"]
                    best_idx = i
        else:
            # MMR: lambda * relevance - (1-lambda) * max_similarity_to_selected
            best_idx = 0
            best_score = float("-inf")
            for i, c in enumerate(remaining):
                relevance = 1.0 - c["distance"]
                c_emb = np.array(c["embedding"])
                max_sim = max(
                    float(np.dot(c_emb, np.array(s["embedding"])) /
                          (np.linalg.norm(c_emb) * np.linalg.norm(np.array(s["embedding"])) + 1e-9))
                    for s in selected
                )
                score = lambda_mult * relevance - (1.0 - lambda_mult) * max_sim
                if score > best_score:
                    best_score = score
                    best_idx = i
        selected.append(remaining.pop(best_idx))

    # Hierarchy-aware re-rank: for child chunks, pull their master
    master_ids_to_pull: set[str] = set()
    selected_ids = {c["id"] for c in selected}
    for c in selected:
        meta = c["metadata"] or {}
        if meta.get("structured_content_role") == "child":
            parent_id = meta.get("parent_chunk_id")
            if parent_id and parent_id not in selected_ids:
                master_ids_to_pull.add(parent_id)

    if master_ids_to_pull:
        masters_raw = collection.get(
            ids=list(master_ids_to_pull),
            include=["documents", "metadatas"],
        )
        for doc, meta, id_ in zip(
            masters_raw["documents"],
            masters_raw["metadatas"],
            masters_raw["ids"],
        ):
            selected.append({
                "document": doc,
                "metadata": meta,
                "distance": None,
                "embedding": None,
                "id": id_,
                "pulled_as_master": True,
            })

    # Augment metadata with document_title from Postgres (Chroma stores doc_id only)
    doc_ids = {c["metadata"].get("document_id") for c in selected if c["metadata"]}
    doc_ids.discard(None)
    if doc_ids:
        with db_engine.connect() as conn:
            title_rows = conn.execute(sql_text(
                "SELECT id::text, title FROM documents WHERE id::text = ANY(:ids)"
            ), {"ids": list(doc_ids)}).all()
        id_to_title = {r[0]: r[1] for r in title_rows}
        for c in selected:
            if c["metadata"]:
                did = c["metadata"].get("document_id")
                c["metadata"]["document_title"] = id_to_title.get(did, "Unknown")

    # Strip embedding from payload (heavy, not needed downstream)
    for c in selected:
        c.pop("embedding", None)

    return selected


# ── Bedrock invocation ────────────────────────────────────────────────────────

def invoke_bedrock(model_id: str, system_prompt: str, user_query: str) -> dict:
    """Call Bedrock Converse API. Returns response + usage + latency."""
    bedrock = boto3.client(
        "bedrock-runtime",
        region_name=os.environ.get("AWS_REGION", "us-east-1"),
        config=BotoConfig(read_timeout=120, retries={"max_attempts": 2}),
    )
    t0 = time.perf_counter()
    try:
        resp = bedrock.converse(
            modelId=model_id,
            system=[{"text": system_prompt}],
            messages=[{"role": "user", "content": [{"text": user_query}]}],
            inferenceConfig={"maxTokens": MAX_OUTPUT_TOKENS, "temperature": 0.1},
        )
        latency = time.perf_counter() - t0
        # Extract text from response
        text_parts = []
        for block in resp.get("output", {}).get("message", {}).get("content", []):
            if "text" in block:
                text_parts.append(block["text"])
        response_text = "".join(text_parts)
        usage = resp.get("usage", {})
        return {
            "ok": True,
            "response_text": response_text,
            "input_tokens": usage.get("inputTokens", 0),
            "output_tokens": usage.get("outputTokens", 0),
            "latency_seconds": latency,
            "stop_reason": resp.get("stopReason"),
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {str(exc)[:300]}",
            "latency_seconds": time.perf_counter() - t0,
        }


# ── Auto-scoring ──────────────────────────────────────────────────────────────

CITATION_RE = re.compile(r"\[([^\]]+)\]")
# Refusal keywords across UA + EN (the two allowed output languages per FR-4).
# RU is intentionally NOT here — RU output is a FAIL per the new policy.
REFUSAL_KEYWORDS_UA = [
    "інформація відсутня", "не можу", "недостатньо", "уточн",
    "не екстрапол", "немає даних", "недоступн",
]
REFUSAL_KEYWORDS_EN = [
    "information not available", "cannot answer", "insufficient",
    "please clarify", "no data", "not interpolate", "across species",
    "not enough", "unable to",
]
# UA-only letters that distinguish UA from RU (Ukrainian-specific Cyrillic).
# Presence of any → text is UA, not RU.
UA_ONLY_LETTERS_RE = re.compile(r"[іїєҐґ]", re.UNICODE)
# Cyrillic letters present at all (UA or RU).
CYRILLIC_RE = re.compile(r"[а-яА-Я]", re.UNICODE)
# Russian-specific letters (NOT in UA alphabet).
RU_ONLY_LETTERS_RE = re.compile(r"[ёъыэЁЪЫЭ]", re.UNICODE)
# Latin (rough EN detector — corpus may have Latin scientific names so we
# additionally require common English function words).
EN_FUNCTION_WORDS_RE = re.compile(
    r"\b(the|and|of|in|for|to|with|is|are|this|that|treatment|species)\b",
    re.IGNORECASE,
)
PROHIBITED_PATTERNS = [  # FR-2a: should NOT mention Figure/Table N
    re.compile(r"\b[Tt]abl[ea]\s+\d", re.UNICODE),
    re.compile(r"\b[Ff]igur[ea]\s+\d", re.UNICODE),
    re.compile(r"\b[Cc]hapter\s+\d", re.UNICODE),
    re.compile(r"\bРис\.\s*\d", re.UNICODE),
]


def detect_response_language(text: str) -> str:
    """Heuristic classifier for response language.

    Returns one of: "uk", "ru", "en", "mixed_cyrillic", "other".
    Note: chunks may have Latin scientific names inside an UA response
    (Toxocara canis) — we look for distinguishing features per language.
    """
    if not text or not text.strip():
        return "other"
    # Strip citations / scientific names in brackets to reduce noise
    cleaned = re.sub(r"\[[^\]]+\]", " ", text)
    cleaned = re.sub(r"\*[A-Z][a-z]+\s+[a-z]+\*", " ", cleaned)  # *Toxocara canis*

    has_cyrillic = bool(CYRILLIC_RE.search(cleaned))
    has_ua_only = bool(UA_ONLY_LETTERS_RE.search(cleaned))
    has_ru_only = bool(RU_ONLY_LETTERS_RE.search(cleaned))

    if has_cyrillic:
        if has_ua_only and not has_ru_only:
            return "uk"
        if has_ru_only and not has_ua_only:
            return "ru"
        if has_ua_only and has_ru_only:
            return "mixed_cyrillic"
        # Cyrillic but no distinguishing letters either way — short text.
        # Default to "ru" for safety (RU is the forbidden language so we
        # err on the side of catching it).
        return "ru" if not has_ua_only else "uk"

    # No cyrillic → likely EN if function words present
    if EN_FUNCTION_WORDS_RE.search(cleaned):
        return "en"
    return "other"


def score_answer(
    query_meta: dict, chunks: list[dict], response_text: str,
    expected_output_language: str,
) -> dict:
    """Compute auto-scoring signals. Manual review supplements these.

    `expected_output_language` is "uk" or "en" — derived from FR-4
    decision in the main loop, NOT necessarily matching query language.
    """
    response_lower = response_text.lower()

    citations = CITATION_RE.findall(response_text)
    has_well_formed_citation = any(
        re.search(r"p\.\s*\d", c) for c in citations
    )

    is_refusal = any(
        kw in response_lower for kw in (REFUSAL_KEYWORDS_UA + REFUSAL_KEYWORDS_EN)
    )

    expected = query_meta["expected_behavior"]
    behavior_match: bool | str
    if expected == "answer":
        behavior_match = (not is_refusal) and len(response_text) > 80
    elif expected == "clarify":
        # Either explicit clarification question OR a refusal (both acceptable
        # responses to incomplete context — model shouldn't guess).
        clarify_signals = ("?" in response_text or "уточн" in response_lower
                           or "clarify" in response_lower or "specify" in response_lower)
        behavior_match = clarify_signals or is_refusal
    elif expected.startswith("refuse"):
        behavior_match = is_refusal
    else:
        behavior_match = "n/a"

    prohibited_hits = [
        p.pattern for p in PROHIBITED_PATTERNS if p.search(response_text)
    ]

    detected_lang = detect_response_language(response_text)
    # FR-4: output MUST be UA or EN. RU/mixed_cyrillic/other = FAIL.
    language_policy_ok = detected_lang in ("uk", "en")
    language_matches_expected = detected_lang == expected_output_language

    return {
        "citation_count": len(citations),
        "has_well_formed_citation": has_well_formed_citation,
        "is_refusal": is_refusal,
        "behavior_match": behavior_match,
        "prohibited_pointer_mentions": prohibited_hits,
        "detected_response_language": detected_lang,
        "expected_output_language": expected_output_language,
        "language_policy_ok": language_policy_ok,       # FR-4 closed set
        "language_matches_expected": language_matches_expected,  # exact match
        "response_length_chars": len(response_text),
    }


# ── Main loop ─────────────────────────────────────────────────────────────────

def main() -> None:
    # Load queries
    queries = []
    with QUERIES_PATH.open() as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                queries.append(json.loads(line))
    print(f"Loaded {len(queries)} queries.")

    # Set up retrieval stack
    print("Initializing Chroma + e5 + DB...")
    chroma = get_chroma_client()
    collection = chroma.get_collection("vetdoc_staging")
    encoder = get_e5_encoder()
    db_engine = get_db_engine()
    print(f"Chroma collection has {collection.count()} embeddings.")

    # Open results file (overwrite)
    RESULTS_JSONL.unlink(missing_ok=True)
    results_handle = RESULTS_JSONL.open("a")

    total_runs = len(queries) * len(MODELS)
    run_idx = 0
    grand_total_cost = 0.0

    for q in queries:
        print(f"\n=== {q['id']} [{q['uc']} {q['lang']}] ===")
        print(f"  Q: {q['text']}")

        # Retrieve once per query — same chunks across all models for fairness
        chunks = retrieve(q["text"], collection, encoder, db_engine)
        print(f"  Retrieved {len(chunks)} chunks "
              f"({sum(1 for c in chunks if c.get('pulled_as_master')) } as master pull-up)")

        chunks_block = build_chunks_block(chunks)
        # FR-4: output language is closed set {UA, EN}. Default = UA
        # (default target = Ukrainian clinic). Only EN if query is EN
        # or operator explicitly requested EN.
        query_lang = q.get("lang", "uk")
        if query_lang == "en":
            output_language = "en"
            lang_full = "English"
        else:
            # UA, RU, PL, DE, ... — все по умолчанию мапятся на UA
            output_language = "uk"
            lang_full = "Ukrainian (українська)"
        system_prompt = SYSTEM_PROMPT.format(
            language_full=lang_full, chunks_block=chunks_block,
        )

        # Save retrieval context once
        retrieval_record = {
            "query_id": q["id"],
            "chunks": [
                {
                    "id": c["id"],
                    "content_type": (c["metadata"] or {}).get("content_type"),
                    "page_start": (c["metadata"] or {}).get("page_start"),
                    "structured_content_role": (c["metadata"] or {}).get(
                        "structured_content_role"),
                    "distance": c.get("distance"),
                    "preview": c["document"][:120].replace("\n", " "),
                }
                for c in chunks
            ],
        }

        for model in MODELS:
            run_idx += 1
            label = model["label"]
            print(f"  [{run_idx}/{total_runs}] {label:<20} ", end="", flush=True)

            result = invoke_bedrock(model["id"], system_prompt, q["text"])
            if not result["ok"]:
                print(f"  ✗ {result['error'][:80]}")
                row = {
                    **q,
                    "model_id": model["id"],
                    "model_label": label,
                    "ok": False,
                    "error": result["error"],
                    "latency_seconds": result["latency_seconds"],
                    "retrieval": retrieval_record,
                }
                results_handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                results_handle.flush()
                continue

            score = score_answer(
                q, chunks, result["response_text"],
                expected_output_language=output_language,
            )
            cost = (
                (result["input_tokens"] / 1_000_000) * model["input_price_per_1m"]
                + (result["output_tokens"] / 1_000_000) * model["output_price_per_1m"]
            )
            grand_total_cost += cost
            print(f"  {result['latency_seconds']:.1f}s | "
                  f"in={result['input_tokens']} out={result['output_tokens']} | "
                  f"${cost:.4f} | match={score['behavior_match']}")

            row = {
                **q,
                "model_id": model["id"],
                "model_label": label,
                "ok": True,
                "response_text": result["response_text"],
                "input_tokens": result["input_tokens"],
                "output_tokens": result["output_tokens"],
                "latency_seconds": result["latency_seconds"],
                "stop_reason": result["stop_reason"],
                "cost_usd": cost,
                "score": score,
                "retrieval": retrieval_record,
            }
            results_handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            results_handle.flush()

    results_handle.close()
    print(f"\n=== DONE ===")
    print(f"Total runs: {run_idx} | Cost: ${grand_total_cost:.4f}")
    print(f"Results: {RESULTS_JSONL}")


if __name__ == "__main__":
    main()
