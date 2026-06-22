import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { apiClient } from "./client";
import { documentsKeys } from "./documents";
import type {
  ParsePagesList,
  ParseReport,
  ParsedPageContent,
  PageReviewRequest,
  GateConflict,
} from "@/types/parse-review";

export const parseReviewKeys = {
  all: (docId: string) => ["parse-review", docId] as const,
  pages: (docId: string, status?: string) =>
    [...parseReviewKeys.all(docId), "pages", status ?? "all"] as const,
  pageParsed: (docId: string, n: number) =>
    [...parseReviewKeys.all(docId), "parsed", n] as const,
  report: (docId: string) => [...parseReviewKeys.all(docId), "report"] as const,
};

export function useParseReport(docId: string | undefined) {
  return useQuery<ParseReport>({
    queryKey: parseReviewKeys.report(docId ?? ""),
    queryFn: async () =>
      (await apiClient.get<ParseReport>(`/documents/${docId}/parse-report`)).data,
    enabled: Boolean(docId),
    refetchInterval: 5000,
  });
}

export function usePages(docId: string | undefined, statusFilter?: string) {
  return useQuery<ParsePagesList>({
    queryKey: parseReviewKeys.pages(docId ?? "", statusFilter),
    queryFn: async () => {
      // 2026-05-25 — Small Animal IM (1608 pages) revealed that the
      // default backend per_page=50 capped PageNavigator to first 50
      // pages. Pass per_page=2000 to fetch the whole page list in one
      // go; covers any realistic veterinary textbook. Backend max is
      // le=2000 (api/parse_review.py).
      const params: Record<string, string | number> = { per_page: 2000 };
      if (statusFilter) params.status = statusFilter;
      const { data } = await apiClient.get<ParsePagesList>(
        `/documents/${docId}/pages`,
        { params },
      );
      return data;
    },
    enabled: Boolean(docId),
    refetchInterval: 5000,
  });
}

export function usePageParsed(
  docId: string | undefined,
  pageNumber: number | undefined,
) {
  return useQuery<ParsedPageContent>({
    queryKey: parseReviewKeys.pageParsed(docId ?? "", pageNumber ?? 0),
    queryFn: async () =>
      (await apiClient.get<ParsedPageContent>(
        `/documents/${docId}/pages/${pageNumber}/parsed`,
      )).data,
    enabled: Boolean(docId && pageNumber),
  });
}

export function pageImageUrl(docId: string, pageNumber: number): string {
  return `/api/documents/${docId}/pages/${pageNumber}/image`;
}

export function useReviewPage(docId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (vars: { page_number: number; payload: PageReviewRequest }) => {
      const { data } = await apiClient.post(
        `/documents/${docId}/pages/${vars.page_number}/review`,
        vars.payload,
      );
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: parseReviewKeys.all(docId) });
      qc.invalidateQueries({ queryKey: documentsKeys.detail(docId) });
    },
  });
}

export interface ApproveResult {
  ok: boolean;
  conflict?: GateConflict;
}

export function useApproveParsing(docId: string) {
  const qc = useQueryClient();
  return useMutation<ApproveResult, Error, void>({
    mutationFn: async () => {
      try {
        await apiClient.post(`/documents/${docId}/approve-parsing`, {});
        return { ok: true };
      } catch (e: any) {
        if (e?.response?.status === 409) {
          return { ok: false, conflict: e.response.data as GateConflict };
        }
        throw e;
      }
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: parseReviewKeys.all(docId) });
      qc.invalidateQueries({ queryKey: documentsKeys.detail(docId) });
    },
  });
}
