import type { DoclingLabel } from "./parse-review";

export interface RuleCondition {
  docling_label?: DoclingLabel | null;
  text_starts_with?: string | null;
  text_matches?: string | null;
  page_position?: "first_page" | "first_5_pages" | "last_page" | null;
}

export interface RuleAction {
  set_label?: DoclingLabel | null;
  set_include_in_chunks?: boolean | null;
  set_content_role?: string | null;
}

export interface CorrectionRule {
  id: string;
  source_document_id: string | null;
  source_page_no: number | null;
  source_element_index: number | null;
  condition: RuleCondition;
  action: RuleAction;
  description: string;
  is_active: boolean;
  times_applied: number;
  created_at: string;
  updated_at: string;
}

export interface CorrectionRulesList {
  rules: CorrectionRule[];
  total: number;
  active: number;
}
