// Phase 5 LLM Curator API types.
// Mirrors apps/backend/src/vetdoc/schemas/llm_curator.py — keep in sync.

export type CostTier = "green" | "amber" | "red";

export type LLMCuratorRunStatus =
  | "not_started"
  | "queued"
  | "running"
  | "complete"
  | "skipped"
  | "failed";

export type LLMSkippedReason =
  | "cost_too_high"
  | "user_disabled"
  | "bedrock_outage";

export interface CostBreakdown {
  role_pass_usd: number;
  group_pass_usd: number;
  metadata_pass_usd: number;
}

export interface CostEstimate {
  estimate_usd: number;
  tier: CostTier;
  pages: number;
  passes: string[];
  estimated_input_tokens: number;
  estimated_output_tokens: number;
  breakdown: CostBreakdown;
  will_auto_run: boolean;
}

export interface LLMCuratorStatus {
  document_id: string;
  status: LLMCuratorRunStatus;
  cost_estimate_usd: number | null;
  cost_actual_usd: number | null;
  skipped_reason: LLMSkippedReason | null;
  forced_run_at: string | null; // ISO 8601 datetime
  passes_completed: string[];
  pages_total: number | null;
  pages_processed: number | null;
  pages_failed: number | null;
}

export interface ForceRunRequest {
  acknowledged_estimate_usd: number;
  confirmation_text: string;
}

export interface ForceRunResponse {
  document_id: string;
  task_id: string;
  forced_run_at: string;
  acknowledged_estimate_usd: number;
}

export interface DismissResponse {
  document_id: string;
  skipped_reason: LLMSkippedReason;
}

// Sprint 4.6.3 — manual run trigger for green/amber tier documents
// when auto-run is disabled (LLM_CURATOR_ENABLED=False) or after a
// previous dismiss. Red tier still requires the ForceRunModal flow.
export interface RunNowResponse {
  document_id: string;
  task_id: string;
  estimate_usd: number;
  tier: "green" | "amber";
}

// Exact string the curator must type to enable the force-run button.
// Backend re-validates against the same constant.
export const FORCE_RUN_CONFIRMATION_TEXT =
  "I understand this will cost up to $50";
