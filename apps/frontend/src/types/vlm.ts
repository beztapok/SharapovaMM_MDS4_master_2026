export interface VLMDescriptionRead {
  text: string;
  kind: string | null;
  model_id: string;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  stop_reason: string;
  latency_seconds: number;
  cost_usd: number;
}

export interface DescribeResponse {
  document_id: string;
  picture_index: number;
  page_number: number;
  description: VLMDescriptionRead;
}

export interface PictureSummary {
  picture_index: number;
  page_number: number;
  classification: string | null;
  has_caption: boolean;
  described: boolean;
  described_at_model: string | null;
  cost_usd: number | null;
}

export interface VLMStatus {
  document_id: string;
  vlm_enabled: boolean;
  model_id: string;
  total_pictures: number;
  described: number;
  pending: number;
  total_cost_usd: number;
  pictures: PictureSummary[];
}

export interface VLMHealth {
  status: "healthy" | "disabled" | "unavailable";
  model_id: string;
  region: string;
  detail: string;
}

export interface DescribeBatchResponse {
  document_id: string;
  requested: number;
  described: number;
  skipped: number;
  failed: number;
  total_cost_usd: number;
  errors: string[];
}
