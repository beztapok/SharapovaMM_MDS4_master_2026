export type ContentType = "text" | "table" | "image_caption" | "protocol";
export type ValidationStatus =
  | "pending"
  | "needs_review"
  | "approved"
  | "rejected"
  | "error";
export type ValidationKind = "dosage" | "contraindication" | "general";

export type DrugMentionedAs =
  | "dosage"
  | "contraindication"
  | "indication"
  | "interaction"
  | "side_effect";

export type ConditionRole =
  | "indication"
  | "differential"
  | "complication"
  | "symptom";

export interface DrugMention {
  name_en: string;
  name_uk?: string | null;
  category: string;
  mentioned_as: DrugMentionedAs;
}

export interface ConditionMention {
  name_en: string;
  name_uk?: string | null;
  icd_vet?: string | null;
  role: ConditionRole;
}

export interface Dosage {
  drug: string;
  species: string;
  dose_min: number;
  dose_max: number;
  unit: string;
  route: string;
  frequency: string;
  duration?: string | null;
  notes?: string | null;
}

export interface Relation {
  from_type: string;
  from_value: string;
  relation: string;
  to_type: string;
  to_value: string;
  context?: string | null;
}

export type StructuredContentKind =
  | "decision_tree"
  | "procedure"
  | "matrix"
  | "conditional_dosing"
  | "differential"
  | "correlation"
  | "life_cycle"
  | "geographic_distribution";

export type StructuredContentRole = "master" | "child";

export interface ChunkMetadata {
  species: string[];
  topics: string[];
  drugs: DrugMention[];
  conditions: ConditionMention[];
  dosages: Dosage[];
  relations: Relation[];
  confidence: number;
  // Structured content fields (all nullable — see
  // specs/phase-1-structured-content/spec.md §FR-SC4)
  structured_content_id?: string | null;
  structured_content_kind?: StructuredContentKind | null;
  structured_content_role?: StructuredContentRole | null;
  structured_content_index?: number | null;
  parent_chunk_id?: string | null;
  structure?: Record<string, unknown> | null;
}

export interface ChunkMetadataPatch {
  species?: string[];
  topics?: string[];
  drugs?: DrugMention[];
  conditions?: ConditionMention[];
  dosages?: Dosage[];
  relations?: Relation[];
  confidence?: number;
}

export interface Chunk {
  id: string;
  document_id: string;
  index: number;
  text: string;
  content_type: ContentType;
  page_start: number;
  page_end: number;
  bbox: Record<string, number> | null;
  heading_path: string[];
  source_hash: string;
  validation_status: ValidationStatus;
  created_at: string;
  metadata: ChunkMetadata | null;
}

export interface ChunksList {
  chunks: Chunk[];
  total: number;
}

export interface ValidationCreate {
  kind: ValidationKind;
  status: ValidationStatus;
  note?: string | null;
  validated_by?: string | null;
}

export interface Validation {
  id: string;
  chunk_id: string;
  kind: ValidationKind;
  status: ValidationStatus;
  note: string | null;
  validated_by: string | null;
  validated_at: string;
}

export interface Taxonomy {
  species: string[];
  drug_categories: string[];
  relation_types: string[];
}

export interface IngestionRun {
  id: string;
  chroma_collection: string;
  chunks_pushed: number;
  chunks_skipped: number;
  status: string;
  started_at: string;
  finished_at: string | null;
}

export interface PushResponse {
  document_id: string;
  task_id: string;
  status: "queued";
  approved_chunks: number;
  skipped_chunks: number;
}
