import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiClient } from "./client";
import type { BBox } from "./reparse";

export interface RegionHint {
  hint_id: string;
  bbox: BBox;
  expected_type: string;
  processing_mode: "auto" | "ocr_only" | "vlm_describe";
  description: string;
  applied: boolean;
  applied_at: string | null;
  result_self_ref: string | null;
  suppressed_count: number | null;
  error: string | null;
  created_at: string;
}

export interface RegionHintsList {
  page_number: number;
  pending: RegionHint[];
  applied: RegionHint[];
  total: number;
}

export const regionHintsKeys = {
  forPage: (docId: string, page: number) =>
    ["region-hints", docId, page] as const,
};

export function useRegionHints(docId: string, pageNumber: number) {
  return useQuery<RegionHintsList>({
    queryKey: regionHintsKeys.forPage(docId, pageNumber),
    queryFn: async () =>
      (
        await apiClient.get<RegionHintsList>(
          `/documents/${docId}/pages/${pageNumber}/region-hints`,
        )
      ).data,
  });
}

export interface AddRegionHintPayload {
  bbox: BBox;
  expected_type: string;
  processing_mode?: "auto" | "ocr_only" | "vlm_describe";
  description?: string;
}

/**
 * Result of POST /region-hints (auto-applies, so includes task_id).
 */
export interface AddHintAndApplyResult {
  hint: RegionHint;
  task_id: string;
  status: "processing";
}

export function useAddRegionHint(docId: string) {
  const qc = useQueryClient();
  return useMutation<
    AddHintAndApplyResult,
    Error,
    { page_number: number; payload: AddRegionHintPayload }
  >({
    mutationFn: async (vars) => {
      const { data } = await apiClient.post<AddHintAndApplyResult>(
        `/documents/${docId}/pages/${vars.page_number}/region-hints`,
        vars.payload,
      );
      return data;
    },
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({
        queryKey: regionHintsKeys.forPage(docId, vars.page_number),
      });
    },
  });
}

export interface DeleteHintAndApplyResult {
  deleted_hint_id: string;
  task_id: string;
  status: "processing";
}

export function useDeleteRegionHint(docId: string) {
  const qc = useQueryClient();
  return useMutation<
    DeleteHintAndApplyResult,
    Error,
    { page_number: number; hint_id: string }
  >({
    mutationFn: async (vars) => {
      const { data } = await apiClient.delete<DeleteHintAndApplyResult>(
        `/documents/${docId}/pages/${vars.page_number}/region-hints/${vars.hint_id}`,
      );
      return data;
    },
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({
        queryKey: regionHintsKeys.forPage(docId, vars.page_number),
      });
    },
  });
}
