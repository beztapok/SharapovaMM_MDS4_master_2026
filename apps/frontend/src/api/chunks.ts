import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { apiClient } from "./client";
import { documentsKeys } from "./documents";
import type {
  ChunkMetadata,
  ChunkMetadataPatch,
  ChunksList,
  Taxonomy,
  Validation,
  ValidationCreate,
} from "@/types/chunk";

export const chunksKeys = {
  all: (docId: string) => ["chunks", docId] as const,
  list: (docId: string) => [...chunksKeys.all(docId), "list"] as const,
  taxonomy: ["taxonomy"] as const,
};

export function useChunks(docId: string | undefined, opts?: { pollMs?: number }) {
  return useQuery<ChunksList>({
    queryKey: chunksKeys.list(docId ?? ""),
    queryFn: async () =>
      (await apiClient.get<ChunksList>(`/documents/${docId}/chunks`)).data,
    enabled: Boolean(docId),
    refetchInterval: opts?.pollMs ?? false,
  });
}

export function useTaxonomy() {
  return useQuery<Taxonomy>({
    queryKey: chunksKeys.taxonomy,
    queryFn: async () => (await apiClient.get<Taxonomy>("/taxonomy")).data,
    staleTime: Infinity,
  });
}

export function useTriggerChunking(docId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { data } = await apiClient.post(`/documents/${docId}/chunks`);
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: chunksKeys.all(docId) });
      qc.invalidateQueries({ queryKey: documentsKeys.detail(docId) });
    },
  });
}

/**
 * Re-run chunking on an already-chunked document. Wipes existing chunks
 * and their validations. Allowed from statuses {chunked, validated, pushed,
 * failed} — server returns 409 otherwise.
 */
export function useRechunk(docId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { data } = await apiClient.post(`/documents/${docId}/re-chunk`);
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: chunksKeys.all(docId) });
      qc.invalidateQueries({ queryKey: documentsKeys.detail(docId) });
    },
  });
}

export function usePatchMetadata(docId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (vars: { chunk_id: string; payload: ChunkMetadataPatch }) => {
      const { data } = await apiClient.patch<ChunkMetadata>(
        `/chunks/${vars.chunk_id}/metadata`,
        vars.payload,
      );
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: chunksKeys.list(docId) });
    },
  });
}

export function useCreateValidation(docId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (vars: { chunk_id: string; payload: ValidationCreate }) => {
      const { data } = await apiClient.post<Validation>(
        `/chunks/${vars.chunk_id}/validate`,
        vars.payload,
      );
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: chunksKeys.list(docId) });
    },
  });
}

export interface BulkValidateResult {
  document_id: string;
  processed: number;
  skipped_final: number;
  skipped_already_at_status: number;
  total: number;
  status: string;
  kind: string;
}

export function useBulkValidateChunks(docId: string) {
  const qc = useQueryClient();
  return useMutation<BulkValidateResult, Error, ValidationCreate>({
    mutationFn: async (payload) => {
      const { data } = await apiClient.post<BulkValidateResult>(
        `/documents/${docId}/chunks/validate-all`,
        payload,
      );
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: chunksKeys.all(docId) });
      qc.invalidateQueries({ queryKey: documentsKeys.detail(docId) });
    },
  });
}
