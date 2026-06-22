import { CheckCircle2, ExternalLink, ListChecks, XCircle } from "lucide-react";
import { Link } from "react-router-dom";
import type {
  CitationPayload,
  RetrievedChunkPreview,
} from "@/api/agent";

interface Props {
  citations: CitationPayload[];
  chunks: RetrievedChunkPreview[];
  grounding: {
    citation_count: number;
    grounded_count: number;
    ungrounded_count: number;
    all_grounded: boolean;
  };
}

/**
 * Per-message "Sources" block. Lists every citation extracted from the
 * answer, with a grounded/ungrounded badge and a deep-link into Phase 1
 * parse-review (so the curator can verify the source page in one click).
 */
export function SourcesPanel({ citations, chunks, grounding }: Props) {
  if (citations.length === 0) return null;

  // Build chunk-id → chunk lookup for resolving citation → document_id.
  const chunkById = new Map(chunks.map((c) => [c.chunk_id, c]));

  return (
    <div className="mt-3 rounded-md border border-slate-200 bg-slate-50 p-3">
      <div className="mb-2 flex items-center gap-2 text-xs font-medium text-slate-600">
        <ListChecks className="h-3.5 w-3.5" />
        <span>
          Sources ({grounding.grounded_count}/{grounding.citation_count} grounded)
        </span>
      </div>
      <ul className="space-y-1.5">
        {citations.map((cit, i) => {
          const matched = cit.matched_chunk_id
            ? chunkById.get(cit.matched_chunk_id)
            : null;
          const docId = matched?.document_id;
          const grounded = Boolean(cit.matched_chunk_id);
          return (
            <li
              key={`${cit.raw}-${i}`}
              className="flex items-start gap-2 text-xs"
              data-testid="citation-row"
            >
              {grounded ? (
                <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 flex-shrink-0 text-emerald-600" />
              ) : (
                <XCircle
                  className="mt-0.5 h-3.5 w-3.5 flex-shrink-0 text-rose-500"
                  aria-label="ungrounded"
                />
              )}
              <div className="flex-1">
                <div className="font-mono text-slate-700">{cit.raw}</div>
                {cit.resolved_to_master && (
                  <span className="ml-1 rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700">
                    ↑ master
                  </span>
                )}
              </div>
              {docId && (
                <Link
                  to={`/documents/${docId}/parse-review?page=${cit.page_start}`}
                  className="inline-flex items-center gap-0.5 text-blue-600 hover:underline"
                  data-testid="citation-link"
                  title="Open the source page in Parse Review"
                >
                  open <ExternalLink className="h-3 w-3" />
                </Link>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
