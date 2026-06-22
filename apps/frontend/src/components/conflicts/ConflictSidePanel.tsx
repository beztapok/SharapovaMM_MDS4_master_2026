/**
 * Phase 4 Sprint 4 — one side of the bilateral conflict detail view.
 *
 * Renders document title + lifecycle metadata + chunk preview + raw edge props
 * for either the EXISTING or the INCOMING side.
 */

import { Link } from "react-router-dom";
import { ExternalLink } from "lucide-react";
import { useDocument } from "@/api/documents";
import {
  AUTHORITY_LABELS,
  type AuthorityLevel,
  type Document,
} from "@/types/document";
import type { ConflictSideSnapshot } from "@/api/conflicts";

interface Props {
  side: "existing" | "incoming";
  snapshot: ConflictSideSnapshot;
}

export function ConflictSidePanel({ side, snapshot }: Props) {
  const { data: doc, isLoading } = useDocument(snapshot.doc_id);

  return (
    <div
      data-testid={`conflict-side-${side}`}
      className="space-y-3 rounded-lg border border-slate-200 bg-white p-4"
    >
      <div className="flex items-center justify-between">
        <div>
          <div className="text-xs uppercase tracking-wide text-slate-500">
            {side === "existing" ? "Existing (current)" : "Incoming (new)"}
          </div>
          <div className="text-base font-semibold text-slate-900" data-testid={`conflict-doc-title-${side}`}>
            {doc?.title ?? (isLoading ? "Loading…" : snapshot.doc_id)}
          </div>
        </div>
        <Link
          to={`/documents/${snapshot.doc_id}/parse-review`}
          className="inline-flex items-center gap-1 rounded border border-slate-200 bg-slate-50 px-2 py-1 text-xs font-medium text-slate-600 hover:border-slate-300 hover:bg-slate-100"
          title="Open chunk in parse-review"
          target="_blank"
          rel="noopener noreferrer"
        >
          <ExternalLink className="h-3 w-3" />
          parse-review
        </Link>
      </div>

      {doc && <LifecycleSummary doc={doc} />}

      <div className="text-xs text-slate-500">
        chunk_id: <code className="text-[10px]">{snapshot.chunk_id}</code>
      </div>

      <PropsTable props={snapshot.props} />
    </div>
  );
}

const MONTH_SHORT: Record<number, string> = {
  1: "Jan", 2: "Feb", 3: "Mar", 4: "Apr", 5: "May", 6: "Jun",
  7: "Jul", 8: "Aug", 9: "Sep", 10: "Oct", 11: "Nov", 12: "Dec",
};

function LifecycleSummary({ doc }: { doc: Document }) {
  const items: Array<[string, string]> = [];
  // Combine year + month when both present — gives "Mar 2024" (more
  // useful for tiebreak inspection than two separate badges).
  if (doc.published_year != null) {
    const ymStr =
      doc.published_month != null && MONTH_SHORT[doc.published_month]
        ? `${MONTH_SHORT[doc.published_month]} ${doc.published_year}`
        : String(doc.published_year);
    items.push(["Date", ymStr]);
  }
  if (doc.edition) items.push(["Edition", doc.edition]);
  if (doc.authority_level) {
    items.push(["Authority", AUTHORITY_LABELS[doc.authority_level as AuthorityLevel]]);
  }
  if (doc.publisher) items.push(["Publisher", doc.publisher]);
  if (items.length === 0) {
    return (
      <div className="rounded bg-slate-50 px-2 py-1 text-xs text-slate-500">
        No lifecycle metadata —{" "}
        <Link to={`/documents/${doc.id}`} className="underline">
          set on document page
        </Link>
      </div>
    );
  }
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-slate-600">
      {items.map(([k, v]) => (
        <span key={k}>
          <span className="text-slate-400">{k}:</span> {v}
        </span>
      ))}
    </div>
  );
}

function PropsTable({ props }: { props: Record<string, unknown> }) {
  const entries = Object.entries(props || {});
  if (entries.length === 0) {
    return (
      <div className="rounded bg-slate-50 px-2 py-1 text-xs text-slate-500">
        no edge properties
      </div>
    );
  }
  return (
    <table className="w-full text-xs">
      <tbody className="divide-y divide-slate-100">
        {entries.map(([k, v]) => (
          <tr key={k}>
            <td className="w-32 py-1 pr-2 font-medium text-slate-600 align-top">
              {k}
            </td>
            <td className="py-1 text-slate-800 break-words">
              {formatValue(v)}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function formatValue(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") {
    return String(v);
  }
  try {
    return JSON.stringify(v);
  } catch {
    return String(v);
  }
}
