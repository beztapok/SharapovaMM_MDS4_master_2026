/**
 * Phase 4 Sprint 5 — /curate/taxonomy curator UI.
 *
 * Lists pending taxonomy_suggestions clusters; curator approves /
 * rejects / overrides canonical via ClusterCard. Manual "Mine now"
 * button triggers the admin endpoint when the curator wants to
 * re-scan without waiting for the next IngestionRun.
 *
 * Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
 */

import { useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { Tag } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ClusterCard } from "@/components/taxonomy/ClusterCard";
import {
  useMineTaxonomy,
  useTaxonomySuggestionDetail,
  useTaxonomySuggestions,
  type KindFilter,
  type StatusFilter,
  type SuggestionsFilter,
  type TaxonomySuggestionListItem,
} from "@/api/taxonomy";

const PAGE_SIZE = 25;

const STATUS_CHIPS: { value: StatusFilter; label: string }[] = [
  { value: "pending", label: "Pending" },
  { value: "approved", label: "Approved" },
  { value: "rejected", label: "Rejected" },
  { value: "archived", label: "Archived" },
  { value: "all", label: "All" },
];
const KIND_CHIPS: { value: KindFilter; label: string }[] = [
  { value: "all", label: "All kinds" },
  { value: "drug", label: "Drugs" },
  { value: "condition", label: "Conditions" },
];

export function CurateTaxonomyPage() {
  const [searchParams, setSearchParams] = useSearchParams();

  const status = (searchParams.get("status") as StatusFilter | null) ?? "pending";
  const kind = (searchParams.get("kind") as KindFilter | null) ?? "all";
  const offset = Number.parseInt(searchParams.get("offset") ?? "0", 10) || 0;

  const filter: SuggestionsFilter = useMemo(
    () => ({ status, kind, limit: PAGE_SIZE, offset }),
    [status, kind, offset],
  );

  const { data, isLoading, error } = useTaxonomySuggestions(filter, {
    pollMs: 10_000,
  });
  const mineMutation = useMineTaxonomy();

  function patchParam(key: string, value: string | null) {
    const next = new URLSearchParams(searchParams);
    if (value === null || value === "") next.delete(key);
    else next.set(key, value);
    if (key !== "offset") next.delete("offset");
    setSearchParams(next, { replace: true });
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-semibold">
            <Tag className="h-6 w-6 text-indigo-600" />
            Curate taxonomy
          </h1>
          <p className="text-sm text-slate-500">
            Approve or reject pending alias clusters. Curator-approved
            aliases consolidate graph nodes on the next rebuild —{" "}
            <em>zero IT involvement</em>.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="outline"
            onClick={() => mineMutation.mutate()}
            disabled={mineMutation.isPending}
            data-testid="mine-now"
          >
            {mineMutation.isPending ? "Mining…" : "Mine now"}
          </Button>
        </div>
      </div>

      {mineMutation.data && (
        <div
          className="rounded-md border border-blue-200 bg-blue-50 p-3 text-sm text-blue-800"
          data-testid="mine-result-banner"
        >
          Mining done — inserted {mineMutation.data.suggestions_inserted} new
          cluster{mineMutation.data.suggestions_inserted !== 1 && "s"} (
          {mineMutation.data.clusters_analyzed} total, {mineMutation.data.suggestions_skipped_duplicate}{" "}
          deduplicated); scanned {mineMutation.data.chunks_scanned} chunks in{" "}
          {mineMutation.data.duration_seconds.toFixed(1)}s.
        </div>
      )}
      {mineMutation.error && (
        <div className="rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-700">
          Mining failed: {(mineMutation.error as Error).message}
        </div>
      )}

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
          <ChipRow label="Kind">
            {KIND_CHIPS.map((c) => (
              <Chip
                key={c.value}
                active={kind === c.value}
                onClick={() => patchParam("kind", c.value === "all" ? null : c.value)}
                testId={`chip-kind-${c.value}`}
              >
                {c.label}
              </Chip>
            ))}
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
          data-testid="taxonomy-empty"
        >
          No taxonomy suggestions match these filters.
        </div>
      )}
      {data && data.items.length > 0 && (
        <div className="space-y-3" data-testid="taxonomy-list">
          {data.items.map((item) => (
            <ClusterCardLoader key={item.id} item={item} />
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

function ClusterCardLoader({ item }: { item: TaxonomySuggestionListItem }) {
  // We need the full member list for the curator UI; the list endpoint
  // only returns derived counts. Fetch detail per visible card.
  const { data: detail } = useTaxonomySuggestionDetail(item.id);
  return <ClusterCard item={item} detail={detail} />;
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

function ChipRow({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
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
