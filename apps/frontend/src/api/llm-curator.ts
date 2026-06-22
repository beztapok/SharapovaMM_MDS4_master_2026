// Phase 5 LLM Curator API hooks (React Query).
// Pairs with apps/backend/src/vetdoc/api/llm_curator.py.

import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { apiClient } from "./client";
import type {
  CostEstimate,
  DismissResponse,
  ForceRunRequest,
  ForceRunResponse,
  LLMCuratorStatus,
  RunNowResponse,
} from "@/types/llm-curator";

export const llmCuratorKeys = {
  all: ["llm-curator"] as const,
  costEstimate: (docId: string) =>
    [...llmCuratorKeys.all, "cost-estimate", docId] as const,
  status: (docId: string) =>
    [...llmCuratorKeys.all, "status", docId] as const,
};

/** Pure projection — safe to call any time. Cached for ~30s by default. */
export function useLLMCostEstimate(
  documentId: string | undefined,
  opts?: { enabled?: boolean },
) {
  return useQuery<CostEstimate>({
    queryKey: llmCuratorKeys.costEstimate(documentId ?? ""),
    queryFn: async () =>
      (
        await apiClient.get<CostEstimate>(
          `/documents/${documentId}/llm-curator/cost-estimate`,
        )
      ).data,
    enabled: Boolean(documentId) && (opts?.enabled ?? true),
    staleTime: 30_000,
  });
}

/** Polled while task is running. Default 3s while not in terminal state. */
export function useLLMCuratorStatus(
  documentId: string | undefined,
  opts?: { pollMs?: number; enabled?: boolean },
) {
  return useQuery<LLMCuratorStatus>({
    queryKey: llmCuratorKeys.status(documentId ?? ""),
    queryFn: async () =>
      (
        await apiClient.get<LLMCuratorStatus>(
          `/documents/${documentId}/llm-curator/status`,
        )
      ).data,
    enabled: Boolean(documentId) && (opts?.enabled ?? true),
    refetchInterval: (query) => {
      // Stop polling once we reach a terminal state to avoid wasted DB queries.
      const data = query.state.data;
      if (!data) return opts?.pollMs ?? 3000;
      if (data.status === "complete" || data.status === "skipped" || data.status === "failed") {
        return false;
      }
      return opts?.pollMs ?? 3000;
    },
  });
}

/** UC5-8 force-run. Invalidates status + estimate so the UI immediately
 * reflects the new ``forced_run_at`` + queued state. */
export function useForceRunLLMCurator(documentId: string | undefined) {
  const queryClient = useQueryClient();
  return useMutation<ForceRunResponse, Error, ForceRunRequest>({
    mutationFn: async (payload) => {
      const { data } = await apiClient.post<ForceRunResponse>(
        `/documents/${documentId}/llm-curator/force-run`,
        payload,
      );
      return data;
    },
    onSuccess: () => {
      if (!documentId) return;
      queryClient.invalidateQueries({
        queryKey: llmCuratorKeys.status(documentId),
      });
      queryClient.invalidateQueries({
        queryKey: llmCuratorKeys.costEstimate(documentId),
      });
    },
  });
}

/** Sprint 4.6.3 — manual trigger when auto-run is disabled. Green/amber
 * tier only; red tier rejected with 409 and routed to ForceRunModal. */
export function useRunLLMCuratorNow(documentId: string | undefined) {
  const queryClient = useQueryClient();
  return useMutation<RunNowResponse, Error, void>({
    mutationFn: async () => {
      const { data } = await apiClient.post<RunNowResponse>(
        `/documents/${documentId}/llm-curator/run-now`,
      );
      return data;
    },
    onSuccess: () => {
      if (!documentId) return;
      queryClient.invalidateQueries({
        queryKey: llmCuratorKeys.status(documentId),
      });
      queryClient.invalidateQueries({
        queryKey: llmCuratorKeys.costEstimate(documentId),
      });
    },
  });
}

/** Curator opts out of LLM curator for this document. */
export function useDismissLLMCurator(documentId: string | undefined) {
  const queryClient = useQueryClient();
  return useMutation<DismissResponse, Error, void>({
    mutationFn: async () => {
      const { data } = await apiClient.patch<DismissResponse>(
        `/documents/${documentId}/llm-curator/dismiss`,
      );
      return data;
    },
    onSuccess: () => {
      if (!documentId) return;
      queryClient.invalidateQueries({
        queryKey: llmCuratorKeys.status(documentId),
      });
    },
  });
}
