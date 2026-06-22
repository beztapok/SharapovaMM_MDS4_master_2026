# VetDoc QA Pipeline — Workflows

End-to-end flow from PDF upload to ChromaDB. For diagrams, see `docs/architecture.md`. For shared conventions, see `docs/conventions.md`.

**Demo access.** The deployed demo is gated behind nginx HTTP Basic Auth (temporary, until an RBAC module lands), covering the SPA, `/api`, and `/api/agent`. See the README for credential management.

## 1. Upload

| Step | Component | Action |
|---|---|---|
| 1.1 | Frontend | `POST /api/documents` (multipart, includes `title`) |
| 1.2 | Backend | Save PDF to `uploads/{uuid}.pdf`, create `Document(status=PENDING)`, enqueue `parse_pdf.delay(doc_id)` to `parsing` queue |
| 1.3 | Backend | Respond `202 {id, status}` |

## 2. Parse + Auto-QA (single Celery task)

`worker-parsing` picks up `parse_pdf`. Steps inside the task:

| Step | Action | Output |
|---|---|---|
| 2.1 | `Document.status = PARSING` | DB update |
| 2.2 | `Docling.parse(pdf, ocr_langs="eng+ukr")` | `parsed.json` |
| 2.3 | `pdftoppm -png -r 110 input.pdf processed/{doc_id}/pages/page` | `page-001.png` … |
| 2.4 | For each page: `run_page_checks` (empty / OCR / Cyrillic / table) | `parse_pages` rows with status + warnings |
| 2.5 | `celery.update_state(state="PROGRESS", meta={current, total, percent})` | UI progress |
| 2.6 | `run_document_checks` (page count, heading hierarchy, encoding summary) | `parse_reports` row |
| 2.7 | `Document.status = PARSED` | DB update |

## 3. Manual Review (Parse Review UI)

| Step | UI action | API call |
|---|---|---|
| 3.1 | Open report | `GET /api/documents/{id}/parse-report` |
| 3.2 | List problematic pages | `GET /api/documents/{id}/pages?status=error,warning` |
| 3.3 | Open side-by-side for page N | `GET /pages/{n}/image` + `GET /pages/{n}/parsed` |
| 3.4 | Approve/reject page with note | `POST /pages/{n}/review {status, reviewer_note}` |
| 3.5 | Side effect | `Document.status → PARSE_REVIEWING` |

**Default view — Elements (per-element review).** Parse Review opens in the **Elements view**, not the rendered-markdown view: reviewers work per-element (role/inclusion overrides, LLM verdicts, element re-parse) far more than they read rendered text. A **"Parsed text"** tab remains available for the rendered-markdown view.

**Section visual grouping.** In the Elements view a heading (Docling `*_header` label) and the body elements beneath it (up to the next heading) are shown visually grouped — a continuous left accent bar (solid on the heading row, light on the body rows) plus a bold heading and a **"Section heading"** tag — so a reviewer can verify a heading travels together with its text. This mirrors the chunker's heading+body merge (§5).

**Per-element re-parse (visible feedback).** Clicking the re-parse (↻) control on an element opens a **"Re-parse as…"** menu (OCR / VLM modes); after picking, an inline status pill shows **"Re-parsing…"** → **"Updated"** / **"No change"** / **"Re-parse failed"**. It re-runs OCR or the vision model on that element's region only.

## 4. Approve Gate (the only way to unlock chunking)

`POST /api/documents/{id}/approve-parsing`. Invariants checked in `application/review_parsing.py`:

1. `document.status ∈ {PARSED, PARSE_REVIEWING}`
2. Every `parse_pages.status = "error"` row has a non-null `reviewer_note`
3. No `parse_pages.status = "rejected"` rows

Pass → `Document.status = PARSE_APPROVED`.
Fail → `409 {blocking_pages, rejected_pages}`.

**Where the gate lives (discoverability).** The document-level **"Approve document"** button (the gate above; moves `PARSE_REVIEWING → PARSE_APPROVED` and unlocks chunking) is in the **"Final approval"** card at the **bottom** of the Parse Review page. On the document detail page, the **"Chunks Review"** card is locked until the document is approved and shows an actionable hint plus a link **"Go to Parse Review to approve"**.

## 5. Chunk

`POST /api/documents/{id}/chunks`. First check inside the handler:

```python
if document.status != ProcessingStatus.PARSE_APPROVED:
    raise HTTPException(409, "Chunking blocked: complete Parse QA first")
```

Then `LangChainChunker` with veterinary separators.

| Page count | Mode | Response |
|---|---|---|
| ≤ `CHUNKING_SYNC_PAGE_THRESHOLD` (default 50) | Sync in handler | `200 {chunks: [...]}` |
| > threshold | `chunk_document.delay(doc_id)` to `parsing` queue | `202 {task_id}` |

For every chunk: compute `source_hash = sha256(text)` and assemble `heading_path` from heading hierarchy.

## 6. Enrich + Validate

| Endpoint | Purpose |
|---|---|
| `PATCH /api/chunks/{id}/metadata` | Set species (normalized via `taxonomy.py`), topics, drugs, conditions, dosages |
| `POST /api/chunks/{id}/validate` | Record validation result (kind, status, note); update `chunks.validation_status` |

Raw species like `"кіт"` are normalized server-side to `"cat"`. Unknown values → `422`.

## 7. Push to ChromaDB

`POST /api/documents/{id}/push-to-chroma`. Enqueues `embed_and_upsert.delay(doc_id)` on the `embedding` queue.

`worker-embedding`:
1. Selects `chunks WHERE validation_status = 'approved'` (Refusal Mechanism precondition).
2. Embeds with `multilingual-e5-large`.
3. Upserts to ChromaDB `vetdoc_staging` collection. Each vector payload includes:
   - `validation_status`
   - `confidence`
   - `species` (normalized array)
   - `heading_path`
   - `page_start`, `page_end`
   - `document_id`, `document_title`
4. Records `IngestionRun(chunks_pushed=K, chunks_skipped=M, status=DONE)`.

## 8. Add a new book and rebuild the knowledge graph (Phase 3)

After §1-§7 have landed the new chunks in Chroma, the Phase 3 graph
must be re-tagged and rebuilt:

| Step | Command | What it does |
|---|---|---|
| 8.1 | Upload + parse + chunk + validate + push (per §1-§7) | New chunks land in Chroma + Postgres with empty `chunk_metadata.relations` |
| 8.2 (optional) | `curl -X PATCH http://localhost:8000/api/documents/{id}/lifecycle -H 'content-type: application/json' -d '{"published_year": 2024, "edition": "9th ed.", "authority_level": "peer_reviewed"}'` | Populate Phase 4 lifecycle hooks. Graph edges from this doc inherit them. |
| 8.3 | `make auto-tag-relations` (or `make auto-tag-relations-dry` first) | Bedrock Haiku 4.5 fills `chunk_metadata.{drugs, conditions, relations}` for the new approved chunks. Idempotent — already-tagged chunks skip unless `force=true`. ~$0.0001/chunk. |
| 8.4 | `make graph-rebuild` | DETACH DELETE the entire graph + re-MERGE from the updated `chunk_metadata`. Idempotent. ~10s for 400 chunks. |
| 8.5 | `make graph-stats` | Verify counts include the new entities. |
| 8.6 (optional) | `make ragas-bench tag=after-{book-short-name}` | Compare Faithfulness before/after to confirm the new content didn't regress existing queries. |

The retrieval pipeline picks up the new graph automatically — no agent
restart needed (Neo4j driver pool reads the live database).

## 9. Curator workflow: resolving conflicts (Phase 4)

Phase 4 detects disagreements between sources (e.g., BSAVA 2018 says
dose X, BSAVA 2024 says dose Y) and queues them for curator review.
The curator workflow is **fully UI-driven**.

| Step | Action | What happens |
|---|---|---|
| 9.1 | `make detect-conflicts` (or post-IngestionRun async trigger) | `application/detect_conflicts.py` runs 4 Cypher patterns over Neo4j, classifies severity via closed-set map, INSERTs rows into Postgres `conflict_reviews`. Idempotent — UNIQUE composite key never duplicates. AUTO_RESOLVED severities (`category`, `naming`, `topic`) land with status=`auto_resolved` + resolution dict already filled. HITL_REQUIRED (`dose`, `contradict`, `interaction`) land as `pending`. |
| 9.2 | Curator sees `🔔 N` amber badge in AppShell + per-row "Conflicts" column on `/documents` | Both poll `/api/agent/conflicts?status=pending&limit=1` every 60s. Badge renders only when count > 0. |
| 9.3 | Curator clicks badge → `/curate/conflicts` list page | Filter chips: status × severity × document. Default `status=pending`. Each card shows: type, severity, entity → target, document titles, age. Auto-resolved cards rendered in muted state. |
| 9.4 | Curator clicks card → `/curate/conflicts/:id` detail | Side-by-side `ConflictSidePanel` (EXISTING vs INCOMING): document title + lifecycle metadata (year, edition, authority) + chunk_id + edge props + deep-link "parse-review" in new tab. |
| 9.5 | Curator picks `(existing_action, incoming_action)` ∈ `{current, archive}²`, optionally adds note, clicks Apply | `POST /api/agent/conflicts/{id}/resolve`. For each side `action='archive'`: UPDATE `chunks` SET `deprecated_at=NOW()`, `superseded_by_chunk_id=<other_side>`. Status flips to `resolved`. Best-effort Chroma payload sync writes `is_deprecated=True` to the corresponding chunk metadata. |
| 9.6 | (Alternative) curator clicks Defer or Dismiss | Defer = postpone, status=`deferred`, no chunk update. Dismiss = false positive, status=`dismissed`, **note required** (Pydantic enforces). |
| 9.7 | Next agent query automatically excludes deprecated chunks | `core/retriever.build_where_filter()` returns `{"$and": [{validation_status: approved}, {is_deprecated: {$ne: True}}]}` — Chroma multi-clause where. Phase 2 retrieval never sees archived chunks. |
| 9.8 | (Recovery) `make curate-chroma-payload-sync [dry_run=true]` | Bulk reconciler script — diffs Postgres `chunks.deprecated_at` against Chroma `is_deprecated` payload. Fixes transient sync failures from step 9.5. |

**UC5 — "both valid alternatives"**: when curator picks
`existing=current, incoming=current` (rare but legitimate per spec §UC5),
neither chunk is archived. The agent juxtaposes them at retrieval
time: «Согласно BSAVA 2018, protocol A... Согласно BSAVA 2024, protocol B...»

## 10. Curator workflow: approving taxonomy suggestions (Phase 4)

Phase 4 detects clusters of similar entity values that should share a
canonical form (e.g., "hip dysplasia", "canine hip dysplasia", "HD" →
all alias to `"hip dysplasia"`). Mining is automatic; approval is
curator-driven — **zero IT involvement** for adding a new topic
(MSK, cardio, GI).

| Step | Action | What happens |
|---|---|---|
| 10.1 | `make mine-taxonomy-suggestions` (or `/api/agent/admin/mine-taxonomy-suggestions`) | `application/mine_taxonomy_suggestions.mine()` runs: archive_stale(60d) → scan approved chunk_metadata → filter known-canonical → cluster unknown via OR-logic (RapidFuzz ≥ 85 OR e5-cosine ≥ 0.88). Singletons dropped. Each cluster INSERTed into `taxonomy_suggestions` with `status=pending`. Idempotent — sorted-tuple signature dedup against existing pending rows. |
| 10.2 | Curator sees `🏷️ N` indigo badge in AppShell | Polls `/api/agent/taxonomy-suggestions?status=pending&limit=1` every 60s. |
| 10.3 | Curator clicks badge → `/curate/taxonomy` | Filter chips: status × kind. Default `status=pending`. Each `ClusterCard` shows: kind icon, suggested canonical, member list with per-member checkbox + frequency + sample chunk-id preview. |
| 10.4 | (Optional) curator clicks "Override…" | `EditCanonicalDialog` opens, pre-filled with suggested canonical. Curator types preferred form (e.g., the mining job suggested `"cruciate ligament rupture"` but the curator prefers the acronym `"CCL rupture"`). Save returns to card with new value. |
| 10.5 | (Optional) curator unticks members | Each cluster member has a checkbox; unticking removes from `members_to_alias`. Used when the mining job over-grouped (rare on the synthetic golden, common on noisy single-topic corpora — see plan §11 D-22). |
| 10.6 | Curator clicks Approve | `POST /api/agent/taxonomy-suggestions/{id}/approve` with `{canonical, members_to_alias[], note?}`. For each member: row inserted into `taxonomy_aliases_dynamic` (ON CONFLICT DO UPDATE — latest curator decision wins). Suggestion status flips to `approved`, `approved_canonical` recorded. Module-level overlay cache invalidated → next `normalize_*_dyn` call sees the new aliases without waiting for the 60s TTL. |
| 10.7 | (Optional) curator runs `make auto-tag-relations document=<id>` + `make graph-rebuild` | Re-tags chunks belonging to docs that contributed cluster members; rebuilds graph. Drug/Condition nodes consolidate from variants to one canonical node. The approve response includes `chunks_to_retag` count as a heads-up — the actual retag is curator-driven (not auto-triggered) so they can batch multiple approvals before paying the Bedrock $0.0001/chunk + Neo4j rebuild cost. |
| 10.8 | (Alternative) curator clicks Reject | `POST /.../reject` with required note (e.g., "false positive — mining over-grouped two distinct conditions"). Status flips to `rejected`. |
| 10.9 | (Yearly maintenance) `make flatten-dynamic-aliases [kind=condition] [since=2026-05-01]` | Prints PR-ready dict entries for promoting overlay rows into the static `DRUG_ALIASES` / `CONDITION_ALIASES` dicts in `domain/taxonomy.py`. Print-only; after the PR merges, the script also prints the matching DELETE statement to clear the now-redundant overlay rows. |

**Auto-archive**: pending suggestions older than 60 days are archived
on every mining call. The curator can manually un-archive via direct
SQL if needed (no UI button — rare operation).
