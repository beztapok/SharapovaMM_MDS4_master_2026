export type DocumentLanguage = "en" | "uk" | "mixed";

export type ProcessingStatus =
  | "pending"
  | "parsing"
  | "parsed"
  | "parse_reviewing"
  | "parse_approved"
  | "chunking"
  | "chunked"
  | "validated"
  | "pushed"
  | "failed";

// Phase 4 Sprint 0 — closed 4-level authority enum.
// Mirrors apps/backend/src/vetdoc/schemas/document.py::AuthorityLevel.
// Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-1.
export type AuthorityLevel =
  | "peer_reviewed"
  | "guideline"
  | "textbook"
  | "clinic_internal";

export const AUTHORITY_LEVELS: AuthorityLevel[] = [
  "peer_reviewed",
  "guideline",
  "textbook",
  "clinic_internal",
];

export const AUTHORITY_LABELS: Record<AuthorityLevel, string> = {
  peer_reviewed: "Peer-reviewed",
  guideline: "Guideline",
  textbook: "Textbook",
  clinic_internal: "Clinic-internal",
};

export interface Document {
  id: string;
  title: string;
  filename: string;
  language: DocumentLanguage;
  status: ProcessingStatus;
  error: string | null;
  created_at: string;
  updated_at: string;
  // Phase 3 + Phase 4 lifecycle hooks. All nullable.
  published_year: number | null;
  edition: string | null;
  authority_level: AuthorityLevel | null;
  supersedes_doc_id: string | null;
  publisher: string | null;
  // Phase 4 refinement (Alembic 0013) — month for same-year tiebreak
  // in auto-resolver. 1-12 or null.
  published_month: number | null;
  // Phase 1 UX-polish §13 / FR-UX14 — PDF text-layer detection audit.
  // Set after parse_pdf finishes; null for docs uploaded before §13.
  parse_ocr_used: boolean | null;
  parse_ocr_detection_reason: string | null;
  // Phase 1 UX-polish §12.4 / AC-UX13.6 — derived "looks stuck" flag.
  // True when status='parsing' AND no heartbeat for > STALE_PARSE_MINUTES
  // (30 min). Soft signal for the LIST view; the detail page uses
  // /parse-progress for a definitive answer that also calls Celery inspect.
  is_stuck: boolean;
  // Phase 1 UX-polish §12.5 / FR-UX18 — heartbeat snapshot for the
  // inline list-view progress indicator. Null until first heartbeat
  // (worker hasn't started page loop yet) and for any pre-§12 documents.
  parse_progress: {
    current: number | null;
    total: number | null;
    percent: number | null;
    updated_at: string | null;
  } | null;
}

// PATCH /api/documents/{id}/lifecycle body.
// PATCH semantics — missing key means "no change"; explicit null clears.
export interface DocumentLifecycleUpdate {
  published_year?: number | null;
  edition?: string | null;
  authority_level?: AuthorityLevel | null;
  publisher?: string | null;
  supersedes_doc_id?: string | null;
  // Phase 4 refinement — month-granular tiebreak. Validated server-side
  // (Pydantic + DB CHECK) to be in [1, 12] or null.
  published_month?: number | null;
}

export interface DocumentList {
  items: Document[];
  total: number;
}

export const STATUS_ORDER: ProcessingStatus[] = [
  "pending",
  "parsing",
  "parsed",
  "parse_reviewing",
  "parse_approved",
  "chunking",
  "chunked",
  "validated",
  "pushed",
];

export const STATUS_LABELS: Record<ProcessingStatus, string> = {
  pending: "Pending",
  parsing: "Parsing",
  parsed: "Parsed",
  parse_reviewing: "Reviewing",
  parse_approved: "Approved",
  chunking: "Chunking",
  chunked: "Chunked",
  validated: "Validated",
  pushed: "Pushed to Chroma",
  failed: "Failed",
};
