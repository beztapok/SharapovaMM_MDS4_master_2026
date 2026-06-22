export type PageStatus =
  | "pending"
  | "ok"
  | "warning"
  | "error"
  | "approved"
  | "rejected";

export interface ParsePage {
  page_number: number;
  status: PageStatus;
  ocr_used: boolean;
  ocr_confidence: number | null;
  text_length: number;
  elements_count: Record<string, number>;
  warnings: string[];
  reviewer_note: string | null;
  reviewed_at: string | null;
  /** Latest created_at across element_overrides[]; null when none.
   *  Compared against reviewed_at to detect unsaved-vs-confirmed overrides. */
  last_override_at: string | null;
}

export interface ParsePagesList {
  pages: ParsePage[];
  total: number;
  pages_by_status: Record<string, number>;
}

export interface ParsedElement {
  element_index: number;
  self_ref: string | null;
  label: string;
  text: string;
  bbox?: { l: number; t: number; r: number; b: number } | null;
  content_role?: string | null;
  content_role_confidence?: number | null;
  content_role_reason?: string | null;
  reviewer_override?: boolean;
  reviewer_include_in_chunks?: boolean | null;
  /** Docling list-group self_ref this element belongs to (label="list"
   *  group). Members of the same group can be batch-toggled together
   *  via the GroupCard UI. null for non-list items. */
  group_ref?: string | null;
  // ── Phase 5 LLM Curator verdict surface (FR-5) ─────────────────────
  // All null when no LLM pass has run for this element yet. When set,
  // the frontend should render the 3-state badge: agreement (llm_role
  // matches content_role), disagreement (different), or low confidence
  // (llm_needs_review=true).
  llm_role?: string | null;
  llm_confidence?: number | null;
  llm_reason?: string | null;
  llm_disagrees_with_heuristic?: boolean;
  llm_needs_review?: boolean;
  llm_prompt_version?: string | null;
  // Phase 5 Sprint 4.5 pivot — true when chunker WILL auto-apply this LLM
  // verdict (confidence ≥ LLM_AUTO_APPLY_THRESHOLD = 0.85). UI uses this
  // to render «LLM auto-applied» as default state instead of «Accept LLM»
  // CTA. Single source of truth: backend computes via _compute_llm_auto_applied.
  llm_auto_applied?: boolean;
}

/**
 * Sprint 4.6 D-12 fix — mirror of backend
 * ``LLM_AUTO_APPLY_THRESHOLD`` (0.85). When ``llm_confidence`` is at
 * or above this value AND the curator hasn't manually overridden the
 * element, the chunker will overwrite ``content_role`` with the LLM's
 * verdict at chunking time. The UI must predict that flip to show the
 * truthful "X of N will go to the knowledge base" counter.
 */
export const LLM_AUTO_APPLY_THRESHOLD = 0.85;

/**
 * Predict the effective content_role AFTER LLM overlay auto-flip
 * runs at chunking time. Mirrors backend
 * ``apply_llm_overlays_inplace`` precedence:
 *   1. Curator override (``reviewer_override=true`` OR explicit
 *      ``reviewer_include_in_chunks``) wins → heuristic role stays.
 *   2. LLM verdict with ``confidence ≥ LLM_AUTO_APPLY_THRESHOLD``
 *      overwrites ``content_role``.
 *   3. Otherwise heuristic role survives.
 *
 * Before Sprint 4.6 the parse-review counter used ``content_role``
 * directly — pre-LLM heuristic state — and showed misleading numbers
 * (e.g. ESCCAP GL3 page 1 "3 of 5 will go" when actually 0 reached the
 * KB because LLM correctly flipped the empty pictures to header_footer
 * at chunking time).
 */
export function predictPostLlmRole(el: ParsedElement): string | null | undefined {
  // Curator override is final — backend overlay also skips auto-flip
  // when reviewer_override is set or reviewer_include_in_chunks is
  // explicit.
  if (el.reviewer_override === true) return el.content_role;
  if (el.reviewer_include_in_chunks !== null && el.reviewer_include_in_chunks !== undefined) {
    return el.content_role;
  }
  // LLM auto-apply at or above threshold.
  if (
    el.llm_role &&
    typeof el.llm_confidence === "number" &&
    el.llm_confidence >= LLM_AUTO_APPLY_THRESHOLD
  ) {
    return el.llm_role;
  }
  return el.content_role;
}

/**
 * Resolve whether an element will reach the chunker given its
 * (post-LLM-overlay) effective role and any reviewer override. Mirrors
 * backend chunker logic. Sprint 4.6 D-12: now uses predictPostLlmRole
 * instead of bare content_role so the "will go to KB" counter doesn't
 * lie about the post-LLM state.
 */
export function elementWillBeChunked(el: ParsedElement): boolean {
  if (el.reviewer_include_in_chunks === true) return true;
  if (el.reviewer_include_in_chunks === false) return false;
  return isInformationalRole(predictPostLlmRole(el));
}

// Closed set of Docling labels we accept in the override dropdown.
// Mirrors backend domain/element_override.DoclingLabel.
export const DOCLING_LABELS = [
  // Body content
  "paragraph",
  "text",
  "section_header",
  "title",
  "list",
  "list_item",
  "caption",
  "footnote",
  "table",
  "picture",
  "chart",
  // Meta / navigation
  "page_header",
  "page_footer",
  "document_index",
  "reference",
] as const;
export type DoclingLabel = (typeof DOCLING_LABELS)[number];

export const DOCLING_LABEL_GROUPS: Array<{ label: string; values: DoclingLabel[] }> = [
  {
    label: "Body content",
    values: [
      "paragraph",
      "text",
      "section_header",
      "title",
      "list",
      "list_item",
      "caption",
      "footnote",
      "table",
    ],
  },
  {
    label: "Media",
    values: ["picture", "chart"],
  },
  {
    label: "Meta / navigation",
    values: [
      "page_header",
      "page_footer",
      "document_index",
      "reference",
    ],
  },
];

// Roles whose elements feed RAG; the rest are META. Sprint 4.6 D-13
// added section_header + caption — they were emitted by LLM-pass but
// not in the informational set → chunker silently dropped, ESCCAP GL3
// page 5 lost the "EXTERNAL PARASITES OF DOGS AND CATS" heading + the
// "Table 1: …" caption. See backend domain/content_role.py — this set
// must stay aligned with backend _INFORMATIONAL.
export const INFORMATIONAL_ROLES = new Set<string>([
  "body_text",
  "table",
  "protocol",
  "faq",
  "clinical_note",
  "section_header",
  "caption",
]);

export function isInformationalRole(role?: string | null): boolean {
  if (!role) return true; // unknown → defaults to informational
  return INFORMATIONAL_ROLES.has(role);
}

export const ROLE_LABELS: Record<string, string> = {
  body_text: "Body",
  table: "Table",
  protocol: "Protocol",
  faq: "FAQ",
  clinical_note: "Clinical note",
  section_header: "Heading",
  caption: "Caption",
  header_footer: "Header/Footer",
  page_number: "Page #",
  watermark: "Watermark",
  legal: "Legal",
  toc: "TOC",
  references: "References",
  ack: "Acknowledgements",
  author_info: "Author info",
  coi: "Conflict of interest",
  contrib: "Author contributions",
  abbreviations: "Abbreviations",
  submission: "Submission info",
  cover_page: "Cover",
  editorial: "Editorial",
};

export interface ContentClassificationSummary {
  status: "ok" | "warning" | "info";
  detail: string;
  total_elements: number;
  informational_count: number;
  meta_count: number;
  breakdown: Record<string, number>;
  low_confidence_count: number;
  low_confidence_samples: Array<{
    page: number;
    role: string;
    confidence: number;
    reason: string;
    text_preview: string;
  }>;
}

export interface ParsedPageContent {
  page_number: number;
  markdown: string;
  elements: ParsedElement[];
  ocr_used: boolean;
  ocr_confidence: number | null;
  text_length: number;
  page_width_pt?: number | null;
  page_height_pt?: number | null;
}

export interface ParseReportGate {
  can_approve: boolean;
  reason: string | null;
  blocking_pages: number[];
  rejected_pages: number[];
}

export interface CheckResult {
  status: "ok" | "warning" | "error" | "info";
  detail: string;
}

export interface ParseReport {
  document_id: string;
  total_pages: number;
  pages_ok: number;
  pages_warning: number;
  pages_error: number;
  pages_reviewed: number;
  pages_approved: number;
  pages_rejected: number;
  checks: Record<string, CheckResult>;
  elements_summary: {
    paragraphs?: number;
    tables?: number;
    images?: number;
    lists?: number;
    headings?: Record<string, number>;
  };
  gate: ParseReportGate;
}

export interface PageReviewRequest {
  status: "approved" | "rejected" | "warning";
  reviewer_note?: string | null;
}

export interface GateConflict {
  detail: string;
  blocking_pages: number[];
  rejected_pages: number[];
}

// Friendly labels for warning codes — surfaced in the UI.
export const WARNING_LABELS: Record<string, string> = {
  EMPTY_PAGE: "Empty page",
  VERY_SHORT_PAGE: "Very short",
  OCR_NOT_USED: "OCR not used",
  OCR_NO_CONFIDENCE: "OCR confidence missing",
  OCR_LOW_CONFIDENCE: "Low OCR confidence",
  OCR_MEDIUM_CONFIDENCE: "Medium OCR confidence",
  ENCODING_NA: "Encoding N/A",
  ENCODING_EMPTY: "Encoding (empty)",
  ENCODING_MOJIBAKE: "Mojibake detected",
  ENCODING_NO_CYRILLIC: "No Cyrillic",
  TABLE_NA: "No tables",
  TABLE_SUSPICIOUS: "Suspicious table",
  TABLE_OK: "Tables OK",
};
