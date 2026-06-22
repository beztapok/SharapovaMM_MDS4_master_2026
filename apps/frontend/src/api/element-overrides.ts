import { useMutation, useQueryClient } from "@tanstack/react-query";
import { apiClient } from "./client";
import { parseReviewKeys } from "./parse-review";
import type { DoclingLabel } from "@/types/parse-review";

export interface TypeOverridePayload {
  new_label: DoclingLabel;
  reason?: string;
  create_correction_rule?: boolean;
  rule_description?: string;
}

export interface TypeOverrideResult {
  element_index: number;
  self_ref: string | null;
  old_label: string;
  new_label: string;
  rule_id: string | null;
  rule_created: boolean;
}

export function useOverrideElementType(docId: string) {
  const qc = useQueryClient();
  return useMutation<
    TypeOverrideResult,
    Error,
    { page_number: number; element_index: number; payload: TypeOverridePayload }
  >({
    mutationFn: async (vars) => {
      const { data } = await apiClient.patch<TypeOverrideResult>(
        `/documents/${docId}/pages/${vars.page_number}/elements/${vars.element_index}/type`,
        vars.payload,
      );
      return data;
    },
    onSuccess: (_data, vars) => {
      // Invalidate the parsed-page response so the right pane re-renders
      // with the new label badge.
      qc.invalidateQueries({
        queryKey: parseReviewKeys.pageParsed(docId, vars.page_number),
      });
    },
  });
}

export interface InclusionTogglePayload {
  include_in_chunks: boolean;
  reason?: string;
}

export interface InclusionToggleResult {
  element_index: number;
  self_ref: string | null;
  include_in_chunks: boolean;
}

export function useToggleElementInclusion(docId: string) {
  const qc = useQueryClient();
  return useMutation<
    InclusionToggleResult,
    Error,
    { page_number: number; element_index: number; payload: InclusionTogglePayload }
  >({
    mutationFn: async (vars) => {
      const { data } = await apiClient.patch<InclusionToggleResult>(
        `/documents/${docId}/pages/${vars.page_number}/elements/${vars.element_index}/inclusion`,
        vars.payload,
      );
      return data;
    },
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({
        queryKey: parseReviewKeys.pageParsed(docId, vars.page_number),
      });
    },
  });
}
