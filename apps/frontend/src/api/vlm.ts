import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiClient } from "./client";
import type {
  DescribeBatchResponse,
  DescribeResponse,
  VLMHealth,
  VLMStatus,
} from "@/types/vlm";

export const vlmKeys = {
  all: (docId: string) => ["vlm", docId] as const,
  status: (docId: string) => [...vlmKeys.all(docId), "status"] as const,
  health: ["vlm", "health"] as const,
};

export function useVLMHealth() {
  return useQuery<VLMHealth>({
    queryKey: vlmKeys.health,
    queryFn: async () => (await apiClient.get<VLMHealth>("/vlm/health")).data,
    staleTime: 30_000,
    refetchInterval: 60_000,
  });
}

export function useVLMStatus(docId: string | undefined) {
  return useQuery<VLMStatus>({
    queryKey: vlmKeys.status(docId ?? ""),
    queryFn: async () =>
      (await apiClient.get<VLMStatus>(`/documents/${docId}/vlm-status`)).data,
    enabled: Boolean(docId),
  });
}

export function useDescribePicture(docId: string) {
  const qc = useQueryClient();
  return useMutation<
    DescribeResponse,
    Error,
    { picture_index: number; kind?: string }
  >({
    mutationFn: async ({ picture_index, kind }) => {
      const { data } = await apiClient.post<DescribeResponse>(
        `/documents/${docId}/pictures/${picture_index}/describe`,
        kind ? { kind } : {},
      );
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: vlmKeys.status(docId) });
    },
  });
}

export function useDescribeAllVisuals(docId: string) {
  const qc = useQueryClient();
  return useMutation<DescribeBatchResponse, Error, void>({
    mutationFn: async () => {
      const { data } = await apiClient.post<DescribeBatchResponse>(
        `/documents/${docId}/describe-all-visuals`,
        { skip_already_described: true },
        // Batch can be slow on big books; default 30s axios timeout is too tight.
        { timeout: 600_000 },
      );
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: vlmKeys.status(docId) });
    },
  });
}
