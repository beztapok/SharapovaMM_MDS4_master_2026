import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { apiClient } from "./client";
import type {
  Document,
  DocumentLanguage,
  DocumentLifecycleUpdate,
  DocumentList,
} from "@/types/document";

export const documentsKeys = {
  all: ["documents"] as const,
  list: () => [...documentsKeys.all, "list"] as const,
  detail: (id: string) => [...documentsKeys.all, "detail", id] as const,
};

export function useDocuments(opts?: { pollMs?: number }) {
  return useQuery<DocumentList>({
    queryKey: documentsKeys.list(),
    queryFn: async () => (await apiClient.get<DocumentList>("/documents")).data,
    refetchInterval: opts?.pollMs ?? false,
  });
}

export function useDocument(id: string | undefined, opts?: { pollMs?: number }) {
  return useQuery<Document>({
    queryKey: documentsKeys.detail(id ?? ""),
    queryFn: async () =>
      (await apiClient.get<Document>(`/documents/${id}`)).data,
    enabled: Boolean(id),
    refetchInterval: opts?.pollMs ?? false,
  });
}

export interface UploadPayload {
  file: File;
  title: string;
  language: DocumentLanguage;
}

export function useUploadDocument() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (payload: UploadPayload) => {
      const fd = new FormData();
      fd.append("file", payload.file);
      fd.append("title", payload.title);
      fd.append("language", payload.language);
      const { data } = await apiClient.post<Document>("/documents", fd);
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: documentsKeys.list() });
    },
  });
}

export function useDeleteDocument() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (id: string) => {
      await apiClient.delete(`/documents/${id}`);
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: documentsKeys.list() });
    },
  });
}

// Phase 1 UX-polish FR-UX12 — live parse progress snapshot.
// Polled while the document is in status='parsing'; the hook stops
// polling automatically once the status flips to a terminal state.
export interface ParseProgressResponse {
  document_id: string;
  status: string;
  current: number | null;
  total: number | null;
  percent: number | null;
  last_heartbeat_at: string | null;
  seconds_since_heartbeat: number | null;
  celery_task_id: string | null;
  celery_task_state: string | null;
  is_stuck: boolean;
}

export function useParseProgress(
  id: string | undefined,
  opts?: { enabled?: boolean; pollMs?: number },
) {
  return useQuery<ParseProgressResponse>({
    queryKey: [...documentsKeys.detail(id ?? ""), "parse-progress"],
    queryFn: async () =>
      (
        await apiClient.get<ParseProgressResponse>(
          `/documents/${id}/parse-progress`,
        )
      ).data,
    enabled: Boolean(id) && (opts?.enabled ?? true),
    refetchInterval: (query) => {
      const data = query.state.data;
      if (!data) return opts?.pollMs ?? 3000;
      // Stop polling once status leaves 'parsing' — terminal states
      // never change from polling alone.
      if (data.status !== "parsing") return false;
      return opts?.pollMs ?? 3000;
    },
  });
}

// FR-UX13 — curator manually flips a stuck parse to failed.
export interface ReconcileResponse {
  document_id: string;
  previous_status: string;
  new_status: "failed";
  reason: string;
}

export function useReconcileParsing(id: string | undefined) {
  const qc = useQueryClient();
  return useMutation<ReconcileResponse, Error, void>({
    mutationFn: async () => {
      const { data } = await apiClient.post<ReconcileResponse>(
        `/documents/${id}/reconcile-parsing`,
      );
      return data;
    },
    onSuccess: () => {
      if (!id) return;
      qc.invalidateQueries({ queryKey: documentsKeys.detail(id) });
      qc.invalidateQueries({ queryKey: documentsKeys.list() });
    },
  });
}

// Phase 4 Sprint 0 — PATCH /api/documents/{id}/lifecycle.
// Updates corpus-lifecycle metadata (published_year, edition,
// authority_level, publisher, supersedes_doc_id). PATCH semantics — only
// fields present in `payload` are touched; explicit null clears.
export function useUpdateDocumentLifecycle(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (payload: DocumentLifecycleUpdate) => {
      const { data } = await apiClient.patch<Document>(
        `/documents/${id}/lifecycle`,
        payload,
      );
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: documentsKeys.detail(id) });
      qc.invalidateQueries({ queryKey: documentsKeys.list() });
    },
  });
}
