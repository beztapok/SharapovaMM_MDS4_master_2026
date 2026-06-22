# VetDoc QA Pipeline — Architecture (C4)

This document describes the Phase 1 architecture using C4 model diagrams (Mermaid).

For business context, problem statement, and out-of-scope items, see the project plan in `.claude/plans/vetdoc-qa-pipeline-declarative-bumblebee.md`.

## C1 — System Context

```mermaid
flowchart LR
    Dev["👤 Developer<br/>(QA, Phase 1)"]
    Op["👤 Operator<br/>(Phase 2-3, future)"]
    Sys["🖥️ VetDoc QA Pipeline<br/>(this codebase)"]
    Books["📚 Veterinary Books<br/>(PDF, EN/UK)"]
    Chroma["🔢 ChromaDB<br/>(vector store, shared with Phase 2)"]

    Dev -- "uploads PDF<br/>reviews parsing<br/>validates dosages" --> Sys
    Books -. "source of truth" .-> Sys
    Sys -- "approved chunks + metadata" --> Chroma
    Chroma -.-> Op
```

## C2 — Container View

```mermaid
flowchart TB
    subgraph host["macOS host (Apple Silicon)"]
        subgraph docker["Docker network: vetdoc-net"]
            FE["frontend<br/>React 19 + Vite<br/>nginx (prod) / Vite dev<br/>:8080 / :5173"]
            BE["backend<br/>FastAPI + uvicorn<br/>:8000"]
            WP["worker-parsing<br/>Celery<br/>Docling + Tesseract"]
            WE["worker-embedding<br/>Celery<br/>sentence-transformers"]
            PG["postgres:16<br/>:5432"]
            RD["redis:7<br/>:6379"]
            CH["chromadb<br/>:8000 → :8001"]
            FL["flower (dev)<br/>:5555"]
        end
    end

    FE -- HTTP /api --> BE
    BE -- enqueue --> RD
    BE -- read/write --> PG
    BE -- vectors --> CH
    WP -- poll --> RD
    WP -- write --> PG
    WP -- artifacts --> FS["filesystem<br/>./data/uploads<br/>./data/processed"]
    WE -- poll --> RD
    WE -- read approved --> PG
    WE -- upsert --> CH
    FL -- monitor --> RD
```

## Workflow — Parse QA Gate

```mermaid
sequenceDiagram
    participant U as Developer (UI)
    participant API as backend
    participant Q as redis (queue)
    participant W as worker-parsing
    participant DB as postgres

    U->>API: POST /documents (PDF)
    API->>DB: Document(status=PENDING)
    API->>Q: parse_pdf.delay(doc_id)
    API-->>U: 202 {id, status}

    W->>Q: pick task
    W->>DB: Document.status=PARSING
    W->>W: Docling.parse + pdftoppm + per-page QA
    W->>DB: parse_pages × N (status: ok/warning/error)
    W->>DB: parse_report (aggregate, can_approve flag)
    W->>DB: Document.status=PARSED

    loop Manual review
        U->>API: GET /pages?status=error,warning
        U->>API: GET /pages/{n}/image (PNG)
        U->>API: GET /pages/{n}/parsed (Markdown)
        U->>API: POST /pages/{n}/review {approved/rejected, note}
        API->>DB: parse_pages.reviewer_note + status
    end

    U->>API: POST /approve-parsing (GATE)
    alt invariants OK
        API->>DB: Document.status=PARSE_APPROVED
        API-->>U: 200
    else error pages without note OR rejected pages
        API-->>U: 409 {blocking_pages, rejected_pages}
    end

    U->>API: POST /chunks
    Note over API: 409 if status != PARSE_APPROVED
```

## Workflow — Push to ChromaDB (Refusal Mechanism precondition)

```mermaid
sequenceDiagram
    participant U as Developer (UI)
    participant API as backend
    participant Q as redis (queue)
    participant W as worker-embedding
    participant DB as postgres
    participant CH as chromadb

    U->>API: POST /documents/{id}/push-to-chroma
    API->>Q: embed_and_upsert.delay(doc_id)
    API-->>U: 202 {ingestion_run_id}

    W->>Q: pick task
    W->>DB: SELECT chunks WHERE validation_status='approved'
    Note over W: only approved chunks pass<br/>(plan §0.4.1, Refusal precondition)
    W->>W: embed e5-large
    W->>CH: upsert with payload {validation_status,<br/>confidence, species, heading_path,<br/>page_start, page_end}
    W->>DB: ingestion_run(chunks_pushed=K, chunks_skipped=M, status=DONE)
```

## Phase Roadmap

```mermaid
flowchart LR
    P1["Phase 1<br/>QA Pipeline<br/>(this repo)"]
    P2["Phase 2<br/>Agentic RAG"]
    P3["Phase 3<br/>GraphRAG + Eval"]
    P1 -- "approved chunks +<br/>metadata in ChromaDB" --> P2
    P2 -- "validated agent +<br/>chunk_metadata.relations" --> P3
```

Phase 1 closes when the 12 success criteria from plan §0.8 pass. The data structures (chunks.heading_path, chunks.source_hash, chunks.validation_status, chunk_metadata.{drugs,conditions,relations} as typed objects) are designed so that Phases 2 and 3 build on top without re-indexing the corpus.
