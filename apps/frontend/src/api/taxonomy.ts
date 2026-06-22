/**
 * Phase 4 Sprint 5 — /api/agent/taxonomy-suggestions React Query hooks.
 *
 * Backend ref: apps/agent/src/vetdoc_agent/api/taxonomy_suggestions.py
 *   GET    /api/agent/taxonomy-suggestions                — paginated list
 *   GET    /api/agent/taxonomy-suggestions/{id}           — full detail
 *   POST   /api/agent/taxonomy-suggestions/{id}/approve   — write aliases
 *   POST   /api/agent/taxonomy-suggestions/{id}/reject    — note required
 *   POST   /api/agent/admin/mine-taxonomy-suggestions     — manual trigger
 *
 * Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
 */

import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

// ── Shared types ────────────────────────────────────────────────────────────

export type TaxonomyKind = "drug" | "condition";

export type SuggestionStatus =
  | "pending"
  | "approved"
  | "rejected"
  | "archived";

export interface TaxonomySuggestionMember {
  value: string;
  count: number;
  sample_chunk_ids: string[];
}

export interface TaxonomySuggestionListItem {
  id: string;
  kind: TaxonomyKind;
  suggested_canonical: string;
  approved_canonical: string | null;
  status: SuggestionStatus;
  member_count: number;
  total_occurrences: number;
  source_doc_count: number;
  source_run_id: string | null;
  created_at: string;
}

export interface TaxonomySuggestionListResponse {
  items: TaxonomySuggestionListItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface TaxonomySuggestionDetail extends TaxonomySuggestionListItem {
  members: TaxonomySuggestionMember[];
  source_doc_ids: string[];
  resolved_at: string | null;
  resolved_by: string | null;
  note: string | null;
}

// ── Filters ────────────────────────────────────────────────────────────────

export type StatusFilter = SuggestionStatus | "all";
export type KindFilter = TaxonomyKind | "all";

export interface SuggestionsFilter {
  status?: StatusFilter;
  kind?: KindFilter;
  limit?: number;
  offset?: number;
}

function buildSuggestionsQS(filter: SuggestionsFilter): string {
  const params = new URLSearchParams();
  if (filter.status && filter.status !== "all") {
    params.set("status", filter.status);
  }
  if (filter.kind && filter.kind !== "all") {
    params.set("kind", filter.kind);
  }
  params.set("limit", String(filter.limit ?? 50));
  params.set("offset", String(filter.offset ?? 0));
  return params.toString();
}

export const taxonomyKeys = {
  all: ["taxonomy"] as const,
  list: (filter: SuggestionsFilter) =>
    ["taxonomy", "list", filter] as const,
  detail: (id: string) => ["taxonomy", "detail", id] as const,
  pendingCount: ["taxonomy", "pendingCount"] as const,
};

// ── List ───────────────────────────────────────────────────────────────────

export function useTaxonomySuggestions(
  filter: SuggestionsFilter,
  opts?: { pollMs?: number },
) {
  return useQuery<TaxonomySuggestionListResponse>({
    queryKey: taxonomyKeys.list(filter),
    queryFn: async () => {
      const qs = buildSuggestionsQS(filter);
      const res = await fetch(`/api/agent/taxonomy-suggestions?${qs}`);
      if (!res.ok) {
        throw new Error(`Taxonomy suggestions fetch failed: HTTP ${res.status}`);
      }
      return (await res.json()) as TaxonomySuggestionListResponse;
    },
    refetchInterval: opts?.pollMs ?? false,
    staleTime: 5_000,
  });
}

export function usePendingTaxonomyCount(opts?: { pollMs?: number }) {
  // AppShell badge — polls every 60s by default for the global pending count.
  const filter: SuggestionsFilter = { status: "pending", limit: 1 };
  return useQuery<number>({
    queryKey: taxonomyKeys.pendingCount,
    queryFn: async () => {
      const qs = buildSuggestionsQS(filter);
      const res = await fetch(`/api/agent/taxonomy-suggestions?${qs}`);
      if (!res.ok) {
        throw new Error(`Taxonomy count failed: HTTP ${res.status}`);
      }
      const json = (await res.json()) as TaxonomySuggestionListResponse;
      return json.total;
    },
    refetchInterval: opts?.pollMs ?? 60_000,
    staleTime: 30_000,
  });
}

// ── Detail ─────────────────────────────────────────────────────────────────

export function useTaxonomySuggestionDetail(id: string | undefined) {
  return useQuery<TaxonomySuggestionDetail>({
    queryKey: taxonomyKeys.detail(id ?? ""),
    enabled: Boolean(id),
    queryFn: async () => {
      const res = await fetch(`/api/agent/taxonomy-suggestions/${id}`);
      if (!res.ok) {
        throw new Error(`Suggestion detail failed: HTTP ${res.status}`);
      }
      return (await res.json()) as TaxonomySuggestionDetail;
    },
    staleTime: 5_000,
  });
}

// ── Mutations ───────────────────────────────────────────────────────────────

export interface ApproveBody {
  canonical: string;
  members_to_alias: string[];
  note?: string | null;
}

export interface ApproveResponse {
  suggestion: TaxonomySuggestionDetail;
  aliased: number;
  chunks_to_retag: number;
}

async function postJSON<TBody, TRes>(path: string, body: TBody): Promise<TRes> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const detail = await safeDetail(res);
    throw new Error(detail ?? `HTTP ${res.status}`);
  }
  return (await res.json()) as TRes;
}

async function safeDetail(res: Response): Promise<string | null> {
  try {
    const data = await res.json();
    if (typeof data?.detail === "string") return data.detail;
    if (Array.isArray(data?.detail) && data.detail.length > 0) {
      return data.detail
        .map((d: { loc?: string[]; msg?: string }) =>
          `${(d.loc ?? []).slice(-1)[0]}: ${d.msg ?? "invalid"}`,
        )
        .join("; ");
    }
  } catch {
    /* ignore */
  }
  return null;
}

function useInvalidateSuggestion(id: string) {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: taxonomyKeys.detail(id) });
    qc.invalidateQueries({ queryKey: taxonomyKeys.all });
    qc.invalidateQueries({ queryKey: taxonomyKeys.pendingCount });
  };
}

export function useApproveSuggestion(id: string) {
  const invalidate = useInvalidateSuggestion(id);
  return useMutation({
    mutationFn: (body: ApproveBody) =>
      postJSON<ApproveBody, ApproveResponse>(
        `/api/agent/taxonomy-suggestions/${id}/approve`,
        body,
      ),
    onSuccess: invalidate,
  });
}

export function useRejectSuggestion(id: string) {
  const invalidate = useInvalidateSuggestion(id);
  return useMutation({
    mutationFn: (body: { note: string }) =>
      postJSON<{ note: string }, TaxonomySuggestionDetail>(
        `/api/agent/taxonomy-suggestions/${id}/reject`,
        body,
      ),
    onSuccess: invalidate,
  });
}

export interface MineResponse {
  suggestions_inserted: number;
  suggestions_skipped_duplicate: number;
  clusters_analyzed: number;
  chunks_scanned: number;
  drug_values_unknown: number;
  condition_values_unknown: number;
  duration_seconds: number;
}

export function useMineTaxonomy() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      postJSON<Record<string, never>, MineResponse>(
        "/api/agent/admin/mine-taxonomy-suggestions",
        {},
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: taxonomyKeys.all });
      qc.invalidateQueries({ queryKey: taxonomyKeys.pendingCount });
    },
  });
}

// ── Display labels ──────────────────────────────────────────────────────────

export const KIND_LABELS: Record<TaxonomyKind, string> = {
  drug: "Drug",
  condition: "Condition",
};

export const SUGGESTION_STATUS_LABELS: Record<SuggestionStatus, string> = {
  pending: "Pending review",
  approved: "Approved",
  rejected: "Rejected",
  archived: "Archived",
};
