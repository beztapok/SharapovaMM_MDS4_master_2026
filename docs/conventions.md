# VetDoc QA Pipeline — Convention Reference

This document captures conventions that span multiple phases of the project. They MUST hold in Phase 1 so that Phase 2 (Agentic RAG) and Phase 3 (GraphRAG) can be built without re-indexing the corpus.

## 1. Citation format

Every chunk used to support an answer in Phase 2 MUST be citable in this exact form:

```
[{document.title}, {chunk.heading_path[-1]}, p. {page_start}–{page_end}]
```

Examples:
- `[BSAVA Manual of Canine Medicine, "Amoxicillin", p. 287–288]`
- `[Ветеринарна фармакологія, "5.3 Пеніциліни", с. 142]`

This requires three Phase-1 obligations:
1. `document.title` is mandatory at upload time.
2. `chunk.heading_path` is filled by the chunker from the heading hierarchy of the parsed document.
3. `chunk.page_start` and `chunk.page_end` are filled by the chunker from element bbox / page indices.

Without all three, Phase 2 cannot produce a Traceability Score above the ≥96% target.

## 2. Species normalization

Raw species names (`"кіт"`, `"кошка"`, `"feline"`) MUST be passed through `vetdoc.domain.taxonomy.normalize_species` before being persisted to `chunk_metadata.species`. Unknown values raise `422 Unprocessable Entity` at the API layer.

The canonical list of species lives in `apps/backend/src/vetdoc/domain/taxonomy.py` and is mirrored to `apps/frontend/src/lib/taxonomy.ts` via `scripts/sync-taxonomy.py`. Edit only the backend file; never edit the mirror by hand.

## 3. Drug, condition, relation shapes

`chunk_metadata.drugs`, `.conditions`, `.relations`, and `.dosages` are arrays of typed objects, NOT strings. Schemas live in `vetdoc.domain.chunk_metadata`.

Reasoning: in Phase 3 the relations array becomes graph edges; if values were strings, automated graph construction would require LLM disambiguation per edge. Storing typed objects from day one makes that step deterministic.

## 4. Refusal Mechanism precondition

Only chunks with `chunks.validation_status = "approved"` are pushed to ChromaDB. Chunks with status `pending`, `needs_review`, `error`, or `rejected` are filtered out by `worker-embedding`.

The Phase 2 RAG agent additionally inspects `validation_status` (denormalized into the Chroma payload) before using a chunk in an answer. A chunk that the agent refuses to use must surface as a Refusal: "Інформація відсутня у завантажених джерелах." Never as an inferred or interpolated answer.

The system never extrapolates dosage between species. Each `Dosage` record carries its own `species` field. If the agent has dosage for `cat` but the question is about `rabbit`, it MUST refuse, not interpolate.

## 5. Alembic vs application DB driver

- Application uses `DATABASE_URL` (asyncpg) via `create_async_engine`.
- Alembic uses `DATABASE_URL_SYNC` (psycopg3 sync) via standard `engine_from_config`. No `run_async()` wrapping.
- If psycopg3 sync ever causes Alembic issues, fall back to `psycopg2-binary` and `postgresql+psycopg2://` URL scheme. Pick one driver for migrations and stick with it.

## 6. Source-of-truth model

The system never invents medical information. Only the uploaded books are sources of truth. The agent must not browse the internet, must not use general knowledge to fill gaps, and must not generate dosages.

## 7. Phase boundaries

| Phase | Owns | Status |
|---|---|---|
| Phase 1 (this codebase) | Parse, QA Gate, chunk, enrich, validate, push to ChromaDB. Schema and metadata shape. | ✅ DONE |
| Phase 2 | LangGraph agent. MMR retrieval. Citation generation. Refusal Mechanism enforcement. RAG Triad evaluation. | ✅ DONE |
| Phase 3 | Knowledge Graph construction from `chunk_metadata.relations`. U-Retrieval (hybrid vector + graph). RAGAS Faithfulness metrics. Phase 4 schema hooks. | ✅ DONE |
| Phase 4 | Corpus lifecycle: source versioning, conflict detection, supersedence semantics, historical query routing, semantic dedup, recency boost. | 📅 PLANNED (stub at `specs/phase-4-corpus-lifecycle/spec.md`) |

A change in Phase 1 schema that would force Phase 2 or Phase 3 to re-index the entire corpus is a regression and must be flagged.

## 8. Neo4j conventions (Phase 3)

The knowledge graph is **built from Postgres `chunk_metadata`** at `make graph-build` time, not at query time. Closed vocabularies:

- **Node labels** (PascalCase singular): `Drug`, `Condition`, `Species`, `Topic`, `Chunk`. Defined in `apps/agent/src/vetdoc_agent/infrastructure/graph_repository._NODE_LABELS`. Add labels via PR — do not introduce label types ad-hoc in queries.
- **Unique key properties** (one per label): `Drug.name_en`, `Condition.name_en`, `Species.code`, `Topic.name`, `Chunk.chunk_id`. Enforced via `CREATE CONSTRAINT ... IS UNIQUE` at lifespan startup.
- **Relationship types** (UPPER_SNAKE_CASE): the 10 values from `vetdoc.domain.taxonomy.RELATION_TYPES`, uppercased. Plus `MENTIONED_IN` for entity → chunk provenance. Hardcoded in Cypher query bodies; **never** taken from user input or built by string-concat.
- **Cypher parameter style**: every value flows through `$name` placeholders, e.g. `MATCH (d:Drug {name_en: $name}) RETURN d`. String concatenation into Cypher is a security bug — caught by `core/graph_query_builder.py` unit tests.
- **Multi-source edge preservation**: `MERGE` composite key includes `source_doc_id` + `source_chunk_id`. Two documents asserting the same `(Drug)-[INDICATED_FOR]->(Condition)` produce TWO edges with their own provenance. This is the Phase 4 conflict-detection foundation.
- **Edge properties** carry Phase 4 lifecycle hooks: `source_doc_id`, `source_doc_title`, `published_year`, `edition`, `authority_level`, `context` (verbatim excerpt up to 200 chars).

## 9. Retrieval mode (Phase 3)

The agent's retrieval strategy is selected by:

1. **Explicit override** — `retrieval_mode` ∈ `{vector, graph, hybrid}` from the API request or the UI mode dropdown.
2. **Intent-based auto-route** (when `retrieval_mode` is unset) — `core/preprocess.detect_query_intent` classifies the query as `factual`, `definitional`, `list`, or `multi_hop`. Edge `graph/edges.after_preprocess`:
   - `factual` / `definitional` → vector MMR (Phase 2 baseline)
   - `multi_hop` / `list` → hybrid (parallel vector + graph + ranker)

The production hybrid config (Sprint 5 Iter-3) is: `vector_weight=0.8`, `graph_weight=0.2`, `both_source_boost=1.5×`, `min_anchor_hits=2`. Backed by 4 iterations of RAGAS benchmark.

## 10. Conflict resolution conventions (Phase 4)

When two sources disagree on the same `(entity)-[relation]->(target)` edge, the system follows a closed-set policy — no ad-hoc judgement, no LLM in the loop for severity or auto-resolve.

- **Severity classifier**: `{dose, contradict, interaction} → HITL_REQUIRED`, `{category, naming, topic} → AUTO_RESOLVED`. Implementation in `core/conflict_severity.py`. Adding a new conflict type requires updating the map AND `conflict_reviews.type` CHECK constraint AND Pydantic `ConflictType` Literal — one PR, three layers.
- **Auto-resolver lex order**: `(authority_rank desc, published_year desc)`. Authority rank is closed at 4 levels: `peer_reviewed=4 > guideline=3 > textbook=2 > clinic_internal=1`; NULL is treated as clinic_internal. Implementation in `core/conflict_resolver.py::auto_resolve_low_stakes`.
- **Bilateral resolution**: 4 valid combinations of `(existing_action, incoming_action)` ∈ `{current, archive}²`. Single-winner (pick one to archive) is a subset; both-current (UC5 "both valid alternatives across guidelines") and both-archive (rare, both obsolete) are legitimate. The API enforces per-side dropdown — the curator can't accidentally collapse to single-winner via a checkbox.
- **`chunks.deprecated_at` over DELETE**: archived chunks are flagged, not removed. Three reasons: (a) audit trail for defence demo, (b) Chroma payload sync is best-effort and reconciler script handles drift — Postgres stays SoT, (c) un-resolving a conflict is a SQL UPDATE, not a re-insertion.
- **Dose tolerance**: 5% symmetric expansion on BOTH ranges. `[10,20]` vs `[22,30]` overlaps at this tolerance because `21 ∈ [20.9, 31.5]`. Right policy — rounding to 1 sig-fig should NOT flip dose-conflict status. Unit tests targeting "non-overlap" branch use ≥ 2·tolerance gap.
- **Idempotency**: `conflict_reviews` UNIQUE composite is the six-tuple `(entity_label, entity_key, relation_type, target_key, existing_chunk_id, incoming_chunk_id)`. Re-running `make detect-conflicts` never duplicates rows. Cartesian over multiple chunk pairs from the same `(entity, target)` collapses to one row per pair; Sprint 4 UI groups by `(entity, target)` for display.
- **Chroma payload mirror**: when a chunk gets `deprecated_at`, the agent endpoint also writes `is_deprecated=True` to the Chroma metadata for that chunk via `infrastructure/chroma_sync.py`. Best-effort — failures log + the bulk reconciler script catches drift. Retriever filter uses `{"$and": [...]}` multi-clause where (Chroma rejects flat multi-key dict).

## 11. Taxonomy governance (Phase 4)

The static `DRUG_ALIASES` / `CONDITION_ALIASES` in `apps/backend/src/vetdoc/domain/taxonomy.py` are the **thesis-time seed**; runtime curator decisions live in the DB overlay `taxonomy_aliases_dynamic`. The normalize-layer convention enables zero-IT growth.

- **Lookup precedence**: overlay > static > passthrough. Implemented in `core/taxonomy_normalize.py::normalize_drug_dyn / normalize_condition_dyn`. The pure `normalize_drug / normalize_condition` in `domain.taxonomy` remain untouched — they're the static path only.
- **Where to add normalize**: hot paths (`build_graph._entity_endpoint_key`, `auto_tag_relations.parse_extraction`) thread the engine and use `*_dyn` helpers. Tests / scripts without an engine fall back to the static `normalize_*` — both functions accept `engine=None` for backward compatibility.
- **Overlay cache**: module-level dict per kind, 60s TTL, RLock-guarded. `invalidate_cache(kind|None)` is called after every successful write. Without the cache: N×K SQL round-trips per build_graph run. With it: one query per kind per TTL window.
- **Yearly flatten**: `scripts/flatten_dynamic_aliases.py` (or `make flatten-dynamic-aliases`) prints PR-ready dict entries for promoting overlay → static, plus a matching DELETE snippet. Run yearly to keep DB growth bounded and version the canonical vocabulary in code. Print-only — never auto-mutates.
- **Static-vs-dynamic collision**: dynamic overrides static (curator authority). Mining job logs a warning when this happens — it's usually a sign the static dict is stale.
- **Clustering thresholds**: `fuzz_threshold=85` (RapidFuzz token_set_ratio) OR `cosine_threshold=0.88` (e5-large). OR-logic catches both spelling variants (lexical) and acronym↔phrase pairs (semantic). Either alone has known failure modes. Greedy transitive grouping; singletons filtered; suggested canonical = most_frequent with shorter-string tiebreak.
- **Auto-archive**: pending suggestions older than 60 days are archived on every mining call. Curator can manually un-archive via direct SQL if needed (no UI button for this — rare operation).
- **Cluster IS NOT a guarantee**: the mining job surfaces candidates; the curator may untick members in the ClusterCard before approving, or override the suggested canonical via `EditCanonicalDialog`. The UI is the human-in-the-loop step — the system never auto-approves.

## 12. Chunking — heading + body merge

A section heading and the body paragraphs/lists that immediately follow it are merged into ONE chunk. The `LangChainChunker` (`apps/backend/src/vetdoc/infrastructure/chunking/langchain_chunker.py`) accumulates a "subsection buffer" starting at a heading element and flushes it at the next heading, table, image, structured element, or page boundary. The heading text is included in the chunk body AND recorded in `heading_path`. Oversized buffers still split at `chunk_size` (1800 chars).

Reasoning: decorative sub-headings (e.g. "Animal", "Environment") previously fragmented a section into one-chunk-per-paragraph; now a subsection stays coherent for retrieval. Page boundaries still flush, keeping per-page citations clean.

## 13. Structured content — image-description kinds are master-only

The `life_cycle` and `geographic_distribution` structured kinds emit ONLY the master chunk (the VLM narrative describing the single diagram); they are NOT exploded into per-stage / per-transition / per-zoonotic / per-area / per-variant children. The closed set lives in `_MASTER_ONLY_KINDS` in `structured_chunker.py`.

The genuinely tabular kinds — `procedure`, `matrix`, `conditional_dosing`, `decision_tree`, `differential`, `correlation` — KEEP their child chunks; per-row split is meaningful there.

Reasoning: image-description kinds describe one figure, so exploding them over-fragmented a single diagram into ~12–22 tiny chunks. Measured on ESCCAP GL5: a life-cycle figure went 64→5 chunks across 5 figures, a distribution map 22→1; the whole document went 226→146 chunks.

## 14. parsed.json MUST carry a `pages` size map

`parsed.json` must include a top-level `pages` object keyed by page number, each entry carrying `size: {width, height}` in PDF points. The per-page parser's merge (`per_page_parser.py::merge_per_page_raw_json`) assembles it by re-keying each single-page Docling shard's `pages` entry to the real page number and unioning them.

`infrastructure/vlm/image_crop.py` (used by the region re-parse / crop endpoints) depends on this map. Without it every re-parse aborts with "page N metadata missing from parsed.json" (`applied=0`, `failed=1`). Documents parsed before this fix lack the map and need a backfill (e.g. from the PDF mediabox).

## 15. Chroma push is a clean replace (purge-then-upsert)

`embed_and_upsert` (`workers/embedding_tasks.py`) deletes **all** existing Chroma vectors for the document (`collection.delete(where={"document_id": ...})`) **before** upserting the approved chunks. This makes a push idempotent and, crucially, re-chunk-safe.

Reasoning: re-chunking wipes the Postgres chunks and recreates them with **fresh** chunk IDs. Chroma vectors are keyed by chunk id, so a plain `upsert` would leave the previous push's vectors orphaned — two generations of vectors for one document, polluting Phase 2 retrieval. The delete-first contract guarantees Chroma always mirrors exactly the document's current approved chunks. The same delete also clears vectors when a re-validated document ends up with 0 approved chunks. (Discovered 2026-06-15 — a re-chunked + re-pushed document had accumulated stale + current vectors.)
