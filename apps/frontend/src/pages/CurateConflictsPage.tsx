/**
 * Phase 4 Sprint 4 — /curate/conflicts list page.
 *
 * - Filter chips: status (default 'pending') × severity × document.
 * - Pagination (limit + offset; default page size 25).
 * - Each card links to /curate/conflicts/:id.
 *
 * Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-8 List view.
 */

import { useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { Bell } from "lucide-react";
import { ConflictListCard } from "@/components/conflicts/ConflictListCard";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useConflicts, type ConflictsFilter, type SeverityFilter, type StatusFilter } from "@/api/conflicts";
import { useDocuments } from "@/api/documents";

const PAGE_SIZE = 25;
const STATUS_CHIPS: { value: StatusFilter; label: string }[] = [
  { value: "pending", label: "Pending" },
  { value: "auto_resolved", label: "Auto-resolved" },
  { value: "deferred", label: "Deferred" },
  { value: "resolved", label: "Resolved" },
  { value: "dismissed", label: "Dismissed" },
  { value: "all", label: "All" },
];
const SEVERITY_CHIPS: { value: SeverityFilter; label: string }[] = [
  { value: "all", label: "All severities" },
  { value: "HITL_REQUIRED", label: "Manual review" },
  { value: "AUTO_RESOLVED", label: "Auto-resolvable" },
];

export function CurateConflictsPage() {
  const [searchParams, setSearchParams] = useSearchParams();

  const status = (searchParams.get("status") as StatusFilter | null) ?? "pending";
  const severity = (searchParams.get("severity") as SeverityFilter | null) ?? "all";
  const docId = searchParams.get("doc_id") ?? undefined;
  const offset = Number.parseInt(searchParams.get("offset") ?? "0", 10) || 0;

  const filter: ConflictsFilter = useMemo(
    () => ({ status, severity, doc_id: docId, limit: PAGE_SIZE, offset }),
    [status, severity, docId, offset],
  );

  const { data, isLoading, error } = useConflicts(filter, { pollMs: 10_000 });
  const { data: docs } = useDocuments();

  function patchParam(key: string, value: string | null) {
    const next = new URLSearchParams(searchParams);
    if (value === null || value === "") next.delete(key);
    else next.set(key, value);
    // Reset offset on any non-offset change.
    if (key !== "offset") next.delete("offset");
    setSearchParams(next, { replace: true });
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-semibold">
          <Bell className="h-6 w-6 text-amber-600" />
          Curate conflicts
        </h1>
        <p className="text-sm text-slate-500">
          Bilateral resolution queue. Existing chunk vs incoming chunk — decide what stays current and what moves to archive.
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Filters</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <ChipRow label="Status">
            {STATUS_CHIPS.map((c) => (
              <Chip
                key={c.value}
                active={status === c.value}
                onClick={() => patchParam("status", c.value === "pending" ? null : c.value)}
                testId={`chip-status-${c.value}`}
              >
                {c.label}
              </Chip>
            ))}
          </ChipRow>
          <ChipRow label="Severity">
            {SEVERITY_CHIPS.map((c) => (
              <Chip
                key={c.value}
                active={severity === c.value}
                onClick={() => patchParam("severity", c.value === "all" ? null : c.value)}
                testId={`chip-severity-${c.value}`}
              >
                {c.label}
              </Chip>
            ))}
          </ChipRow>
          <ChipRow label="Document">
            <select
              className="h-8 max-w-md rounded-md border border-slate-300 bg-white px-2 text-sm"
              value={docId ?? ""}
              onChange={(e) => patchParam("doc_id", e.target.value || null)}
              data-testid="chip-doc"
            >
              <option value="">All documents</option>
              {(docs?.items ?? []).map((d) => (
                <option key={d.id} value={d.id}>
                  {d.title}
                </option>
              ))}
            </select>
          </ChipRow>
        </CardContent>
      </Card>

      {isLoading && (
        <div className="rounded-lg border border-slate-200 bg-white p-6 text-center text-slate-500">
          Loading…
        </div>
      )}
      {error && (
        <div className="rounded-lg border border-red-200 bg-red-50 p-6 text-red-700">
          {(error as Error).message}
        </div>
      )}
      {data && data.items.length === 0 && (
        <div
          className="rounded-lg border border-slate-200 bg-white p-6 text-center text-slate-500"
          data-testid="conflicts-empty"
        >
          No conflicts match these filters.
        </div>
      )}
      {data && data.items.length > 0 && (
        <div className="space-y-3" data-testid="conflicts-list">
          {data.items.map((item) => (
            <ConflictListCard key={item.id} item={item} />
          ))}
        </div>
      )}

      {data && data.total > PAGE_SIZE && (
        <Pagination
          total={data.total}
          limit={data.limit}
          offset={data.offset}
          onPage={(newOffset) =>
            patchParam("offset", newOffset === 0 ? null : String(newOffset))
          }
        />
      )}
    </div>
  );
}

function Chip({
  active,
  onClick,
  children,
  testId,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
  testId?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      data-testid={testId}
      data-active={active}
      className={
        "rounded-full px-3 py-1 text-xs font-medium transition-colors " +
        (active
          ? "bg-slate-900 text-white"
          : "bg-slate-100 text-slate-700 hover:bg-slate-200")
      }
    >
      {children}
    </button>
  );
}

function ChipRow({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="w-20 shrink-0 text-xs uppercase tracking-wide text-slate-500">
        {label}
      </span>
      <div className="flex flex-wrap items-center gap-2">{children}</div>
    </div>
  );
}

function Pagination({
  total,
  limit,
  offset,
  onPage,
}: {
  total: number;
  limit: number;
  offset: number;
  onPage: (newOffset: number) => void;
}) {
  const page = Math.floor(offset / limit) + 1;
  const totalPages = Math.ceil(total / limit);
  const prev = Math.max(0, offset - limit);
  const next = Math.min((totalPages - 1) * limit, offset + limit);
  return (
    <div className="flex items-center justify-between text-sm text-slate-600">
      <span>
        Page {page} / {totalPages} ({total} total)
      </span>
      <div className="flex items-center gap-2">
        <button
          type="button"
          disabled={offset === 0}
          onClick={() => onPage(prev)}
          className="rounded-md border border-slate-300 px-3 py-1 disabled:opacity-50"
          data-testid="page-prev"
        >
          Previous
        </button>
        <button
          type="button"
          disabled={page >= totalPages}
          onClick={() => onPage(next)}
          className="rounded-md border border-slate-300 px-3 py-1 disabled:opacity-50"
          data-testid="page-next"
        >
          Next
        </button>
      </div>
    </div>
  );
}
