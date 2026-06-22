import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiClient } from "./client";
import { documentsKeys } from "./documents";
import type { IngestionRun, PushResponse } from "@/types/chunk";

export const ingestKeys = {
  runs: (docId: string) => ["ingest", docId, "runs"] as const,
};

export function useIngestionRuns(docId: string | undefined, opts?: { pollMs?: number }) {
  return useQuery<IngestionRun[]>({
    queryKey: ingestKeys.runs(docId ?? ""),
    queryFn: async () =>
      (await apiClient.get<IngestionRun[]>(`/documents/${docId}/ingestion-runs`)).data,
    enabled: Boolean(docId),
    refetchInterval: opts?.pollMs ?? false,
  });
}

export function usePushToChroma(docId: string) {
  const qc = useQueryClient();
  return useMutation<PushResponse, Error, void>({
    mutationFn: async () => {
      const { data } = await apiClient.post<PushResponse>(
        `/documents/${docId}/push-to-chroma`,
      );
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ingestKeys.runs(docId) });
      qc.invalidateQueries({ queryKey: documentsKeys.detail(docId) });
    },
  });
}
