import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiClient } from "./client";
import { parseReviewKeys } from "./parse-review";

export interface BBox {
  l: number;
  t: number;
  r: number;
  b: number;
}

export interface ReparsePayload {
  bbox: BBox;
  expected_type: string;
  processing_mode?: "auto" | "ocr_only" | "vlm_describe";
  /** Default true — auto-suppress overlapping elements (≥50% overlap). */
  replace_overlapping?: boolean;
}

export interface ReparseAccepted {
  task_id: string;
  status: "processing";
}

export interface TaskStatus {
  document_id: string;
  task_id: string;
  state: "PENDING" | "STARTED" | "SUCCESS" | "FAILURE" | string;
  ready: boolean;
  info: any;
}

export function useReparseRegion(docId: string) {
  return useMutation<
    ReparseAccepted,
    Error,
    { page_number: number; payload: ReparsePayload }
  >({
    mutationFn: async (vars) => {
      const { data } = await apiClient.post<ReparseAccepted>(
        `/documents/${docId}/pages/${vars.page_number}/re-parse-region`,
        vars.payload,
      );
      return data;
    },
  });
}

export interface ElementReparsePayload {
  expected_type: string;
  processing_mode?: "auto" | "ocr_only" | "vlm_describe";
}

/**
 * Targeted re-parse: server reads the element's own bbox, no canvas drawing
 * needed. The new element replaces the targeted one 1:1.
 */
export function useReparseElement(docId: string) {
  return useMutation<
    ReparseAccepted,
    Error,
    { page_number: number; element_index: number; payload: ElementReparsePayload }
  >({
    mutationFn: async (vars) => {
      const { data } = await apiClient.post<ReparseAccepted>(
        `/documents/${docId}/pages/${vars.page_number}/elements/${vars.element_index}/re-parse`,
        vars.payload,
      );
      return data;
    },
  });
}

/**
 * Poll a Celery task until it reaches a terminal state.
 * Use refetchInterval guarded by `enabled` so we stop polling once done.
 */
export function useTaskStatus(
  docId: string | undefined,
  taskId: string | undefined,
) {
  const qc = useQueryClient();
  return useQuery<TaskStatus>({
    queryKey: ["task", docId, taskId],
    queryFn: async () => {
      const { data } = await apiClient.get<TaskStatus>(
        `/documents/${docId}/tasks/${taskId}`,
      );
      return data;
    },
    enabled: Boolean(docId && taskId),
    refetchInterval: (q) => {
      const data = q.state.data;
      if (!data) return 1500;
      // Stop polling on terminal states; also kick a parsed-page refresh
      // so the new element shows up in the right pane.
      if (data.state === "SUCCESS" || data.state === "FAILURE") {
        if (data.state === "SUCCESS" && data.info?.page_no) {
          qc.invalidateQueries({
            queryKey: parseReviewKeys.pageParsed(docId ?? "", data.info.page_no),
          });
        }
        return false;
      }
      return 1500;
    },
  });
}

export function pageCropUrl(
  docId: string,
  pageNumber: number,
  bbox: BBox,
): string {
  const q = new URLSearchParams({
    l: String(bbox.l),
    t: String(bbox.t),
    r: String(bbox.r),
    b: String(bbox.b),
  });
  return `/api/documents/${docId}/pages/${pageNumber}/crop?${q.toString()}`;
}
