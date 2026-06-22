import { useMutation, useQueryClient } from "@tanstack/react-query";
import { apiClient } from "./client";
import { parseReviewKeys } from "./parse-review";

export interface DiscardOverridesResult {
  discarded: number;
  region_hints_cleared: number;
  task_id: string | null;
}

export function useDiscardPageOverrides(docId: string) {
  const qc = useQueryClient();
  return useMutation<DiscardOverridesResult, Error, number>({
    mutationFn: async (pageNumber) => {
      const { data } = await apiClient.post<DiscardOverridesResult>(
        `/documents/${docId}/pages/${pageNumber}/discard-overrides`,
      );
      return data;
    },
    onSuccess: (_data, pageNumber) => {
      qc.invalidateQueries({
        queryKey: parseReviewKeys.pageParsed(docId, pageNumber),
      });
      qc.invalidateQueries({ queryKey: parseReviewKeys.pages(docId) });
    },
  });
}

export interface BulkExcludeVars {
  page_number: number;
  element_indices: number[];
}

/** Bulk-PATCH every element on a page to include_in_chunks=false. Implemented
 *  as Promise.all over the existing per-element endpoint to avoid backend
 *  changes for the MVP — see specs/phase-1-ux-polish/spec.md §FR-UX3 + NFR-UX2. */
export function useBulkExcludePageElements(docId: string) {
  const qc = useQueryClient();
  return useMutation<{ count: number }, Error, BulkExcludeVars>({
    mutationFn: async (vars) => {
      await Promise.all(
        vars.element_indices.map((idx) =>
          apiClient.patch(
            `/documents/${docId}/pages/${vars.page_number}/elements/${idx}/inclusion`,
            { include_in_chunks: false },
          ),
        ),
      );
      return { count: vars.element_indices.length };
    },
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({
        queryKey: parseReviewKeys.pageParsed(docId, vars.page_number),
      });
      qc.invalidateQueries({ queryKey: parseReviewKeys.pages(docId) });
    },
  });
}
