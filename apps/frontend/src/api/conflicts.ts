/**
 * Phase 4 Sprint 4 — /api/agent/conflicts React Query hooks.
 *
 * Backend ref: apps/agent/src/vetdoc_agent/api/conflicts.py
 *   GET    /api/agent/conflicts                — paginated list
 *   GET    /api/agent/conflicts/{id}           — full detail with snapshots
 *   POST   /api/agent/conflicts/{id}/resolve   — bilateral resolution
 *   POST   /api/agent/conflicts/{id}/defer
 *   POST   /api/agent/conflicts/{id}/dismiss   — note required
 *
 * Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-8.
 * Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 4 step 1.
 *
 * NOTE: routed via `/api/agent/*` (agent FastAPI on :8002 in dev), not the
 * Phase 1 backend axios client (`/api` → :8000). Same convention as
 * `api/agent.ts`.
 */

import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

// ── Shared discriminated types — must match apps/agent/.../schemas/conflict.py
export type ConflictType =
  | "dose"
  | "contradict"
  | "interaction"
  | "category"
  | "naming"
  | "topic";

export type SeverityTier = "HITL_REQUIRED" | "AUTO_RESOLVED";

export type ConflictStatus =
  | "pending"
  | "resolved"
  | "auto_resolved"
  | "dismissed"
  | "deferred";

export type ConflictAction = "current" | "archive";

export interface ConflictListItem {
  id: string;
  type: ConflictType;
  severity: SeverityTier;
  entity_label: string;
  entity_key: string;
  relation_type: string;
  target_label: string | null;
  target_key: string | null;
  existing_doc_id: string;
  incoming_doc_id: string;
  status: ConflictStatus;
  created_at: string;
}

export interface ConflictListResponse {
  items: ConflictListItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface ConflictSideSnapshot {
  doc_id: string;
  chunk_id: string;
  props: Record<string, unknown>;
}

export interface ConflictDetail extends ConflictListItem {
  existing: ConflictSideSnapshot;
  incoming: ConflictSideSnapshot;
  resolution: { existing_action: ConflictAction; incoming_action: ConflictAction } | null;
  resolved_by: string | null;
  resolved_at: string | null;
  note: string | null;
}

// ── Filters ─────────────────────────────────────────────────────────────────

export type StatusFilter = ConflictStatus | "all";
export type SeverityFilter = SeverityTier | "all";

export interface ConflictsFilter {
  status?: StatusFilter;
  severity?: SeverityFilter;
  doc_id?: string;
  limit?: number;
  offset?: number;
}

function buildConflictsQS(filter: ConflictsFilter): string {
  const params = new URLSearchParams();
  if (filter.status && filter.status !== "all") {
    params.set("status", filter.status);
  }
  if (filter.severity && filter.severity !== "all") {
    params.set("severity", filter.severity);
  }
  if (filter.doc_id) params.set("doc_id", filter.doc_id);
  params.set("limit", String(filter.limit ?? 50));
  params.set("offset", String(filter.offset ?? 0));
  return params.toString();
}

export const conflictsKeys = {
  all: ["conflicts"] as const,
  list: (filter: ConflictsFilter) => ["conflicts", "list", filter] as const,
  detail: (id: string) => ["conflicts", "detail", id] as const,
  pendingCount: ["conflicts", "pendingCount"] as const,
};

// ── List ────────────────────────────────────────────────────────────────────

export function useConflicts(filter: ConflictsFilter, opts?: { pollMs?: number }) {
  return useQuery<ConflictListResponse>({
    queryKey: conflictsKeys.list(filter),
    queryFn: async () => {
      const qs = buildConflictsQS(filter);
      const res = await fetch(`/api/agent/conflicts?${qs}`);
      if (!res.ok) throw new Error(`Conflicts fetch failed: HTTP ${res.status}`);
      return (await res.json()) as ConflictListResponse;
    },
    refetchInterval: opts?.pollMs ?? false,
    staleTime: 5_000,
  });
}

// Tiny hook for the AppShell + Documents-list badges. Polls every 60s; only
// pulls one row (limit=1) — we only need the `total` count.
export function usePendingConflictsCount(opts?: { pollMs?: number; doc_id?: string }) {
  const filter: ConflictsFilter = { status: "pending", limit: 1, doc_id: opts?.doc_id };
  return useQuery<number>({
    queryKey: opts?.doc_id
      ? ([...conflictsKeys.pendingCount, opts.doc_id] as const)
      : conflictsKeys.pendingCount,
    queryFn: async () => {
      const qs = buildConflictsQS(filter);
      const res = await fetch(`/api/agent/conflicts?${qs}`);
      if (!res.ok) throw new Error(`Conflicts count failed: HTTP ${res.status}`);
      const json = (await res.json()) as ConflictListResponse;
      return json.total;
    },
    refetchInterval: opts?.pollMs ?? 60_000,
    staleTime: 30_000,
  });
}

// ── Detail ──────────────────────────────────────────────────────────────────

export function useConflictDetail(id: string | undefined) {
  return useQuery<ConflictDetail>({
    queryKey: conflictsKeys.detail(id ?? ""),
    enabled: Boolean(id),
    queryFn: async () => {
      const res = await fetch(`/api/agent/conflicts/${id}`);
      if (!res.ok) throw new Error(`Conflict detail failed: HTTP ${res.status}`);
      return (await res.json()) as ConflictDetail;
    },
    staleTime: 5_000,
  });
}

// ── Mutations ───────────────────────────────────────────────────────────────

export interface ResolveBody {
  existing_action: ConflictAction;
  incoming_action: ConflictAction;
  note?: string | null;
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

function useInvalidateConflict(id: string) {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: conflictsKeys.detail(id) });
    qc.invalidateQueries({ queryKey: conflictsKeys.all });
    qc.invalidateQueries({ queryKey: conflictsKeys.pendingCount });
  };
}

export function useResolveConflict(id: string) {
  const invalidate = useInvalidateConflict(id);
  return useMutation({
    mutationFn: (body: ResolveBody) =>
      postJSON<ResolveBody, ConflictDetail>(
        `/api/agent/conflicts/${id}/resolve`,
        body,
      ),
    onSuccess: invalidate,
  });
}

export function useDeferConflict(id: string) {
  const invalidate = useInvalidateConflict(id);
  return useMutation({
    mutationFn: (body: { note?: string | null }) =>
      postJSON<{ note?: string | null }, ConflictDetail>(
        `/api/agent/conflicts/${id}/defer`,
        body,
      ),
    onSuccess: invalidate,
  });
}

export function useDismissConflict(id: string) {
  const invalidate = useInvalidateConflict(id);
  return useMutation({
    mutationFn: (body: { note: string }) =>
      postJSON<{ note: string }, ConflictDetail>(
        `/api/agent/conflicts/${id}/dismiss`,
        body,
      ),
    onSuccess: invalidate,
  });
}

// ── Display helpers ─────────────────────────────────────────────────────────

export const CONFLICT_TYPE_LABELS: Record<ConflictType, string> = {
  dose: "Dose",
  contradict: "Indication ↔ Contraindication",
  interaction: "Interaction",
  category: "Category mismatch",
  naming: "Naming",
  topic: "Topic",
};

export const CONFLICT_STATUS_LABELS: Record<ConflictStatus, string> = {
  pending: "Pending",
  resolved: "Resolved",
  auto_resolved: "Auto-resolved",
  dismissed: "Dismissed",
  deferred: "Deferred",
};

export const SEVERITY_LABELS: Record<SeverityTier, string> = {
  HITL_REQUIRED: "Manual review",
  AUTO_RESOLVED: "Auto-resolvable",
};
