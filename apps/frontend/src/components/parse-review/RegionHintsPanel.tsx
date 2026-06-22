import { CheckCircle2, Loader2, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { parseReviewKeys } from "@/api/parse-review";
import { pageCropUrl, useTaskStatus } from "@/api/reparse";
import {
  regionHintsKeys,
  useDeleteRegionHint,
  useRegionHints,
} from "@/api/region-hints";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";

interface Props {
  documentId: string;
  pageNumber: number;
}

/**
 * Per-page list of saved re-parse rules. Each rule was added via the region
 * selector or the per-element ↻ button, and was applied immediately at
 * creation time. The list is here so the reviewer can:
 *   - See what rules drive the current page state
 *   - Delete a rule (page is rebuilt without it)
 *
 * No "Apply" button — apply happens automatically on add/delete.
 */
export function RegionHintsPanel({ documentId, pageNumber }: Props) {
  const qc = useQueryClient();
  const { data, isLoading } = useRegionHints(documentId, pageNumber);
  const delHint = useDeleteRegionHint(documentId);
  const [delTaskId, setDelTaskId] = useState<string | null>(null);
  const delTask = useTaskStatus(
    delTaskId ? documentId : undefined,
    delTaskId ?? undefined,
  );

  // After delete-and-rebuild finishes, refresh the parsed page so the
  // restored elements show up.
  useEffect(() => {
    if (
      delTaskId &&
      (delTask.data?.state === "SUCCESS" || delTask.data?.state === "FAILURE")
    ) {
      qc.invalidateQueries({
        queryKey: parseReviewKeys.pageParsed(documentId, pageNumber),
      });
      qc.invalidateQueries({
        queryKey: regionHintsKeys.forPage(documentId, pageNumber),
      });
      const t = setTimeout(() => setDelTaskId(null), 1500);
      return () => clearTimeout(t);
    }
  }, [delTask.data?.state, delTaskId, qc, documentId, pageNumber]);

  if (isLoading || !data || data.total === 0) return null;

  const allHints = [...data.applied, ...data.pending].sort(
    (a, b) => a.created_at.localeCompare(b.created_at),
  );

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-3">
          <div>
            <CardTitle className="text-base">
              Manual re-parses — page {pageNumber}
            </CardTitle>
            <CardDescription>
              Log of region re-parses on this page. Delete a rule to undo it —
              the page is rebuilt from the original Docling parse + remaining
              rules. {allHints.length} rule{allHints.length === 1 ? "" : "s"} saved.
            </CardDescription>
          </div>
          {delTask.data?.state === "PENDING" ||
          delTask.data?.state === "STARTED" ? (
            <span className="flex items-center text-xs text-slate-600">
              <Loader2 className="mr-1 h-3 w-3 animate-spin" />
              Rebuilding…
            </span>
          ) : null}
        </div>
      </CardHeader>

      <CardContent className="space-y-2">
        <div className="space-y-1">
          {allHints.map((h) => (
            <HintRow
              key={h.hint_id}
              documentId={documentId}
              pageNumber={pageNumber}
              hint={h}
              onDelete={() => {
                delHint.mutate(
                  { page_number: pageNumber, hint_id: h.hint_id },
                  {
                    onSuccess: (result) => setDelTaskId(result.task_id),
                  },
                );
              }}
              deleting={delHint.isPending}
            />
          ))}
        </div>
      </CardContent>
    </Card>
  );
}

interface HintRowProps {
  documentId: string;
  pageNumber: number;
  hint: {
    hint_id: string;
    bbox: { l: number; t: number; r: number; b: number };
    expected_type: string;
    processing_mode: string;
    description: string;
    applied: boolean;
    result_self_ref: string | null;
    suppressed_count: number | null;
    error: string | null;
  };
  onDelete: () => void;
  deleting: boolean;
}

function HintRow({
  documentId,
  pageNumber,
  hint,
  onDelete,
  deleting,
}: HintRowProps) {
  return (
    <div className="flex items-start gap-2 rounded border border-slate-200 bg-slate-50 p-2 text-xs">
      <img
        src={pageCropUrl(documentId, pageNumber, hint.bbox)}
        alt="region preview"
        className="h-16 w-24 rounded border border-slate-300 object-cover"
      />
      <div className="flex-1 space-y-1">
        <div className="flex flex-wrap items-center gap-1">
          <Badge variant="info">{hint.expected_type}</Badge>
          <Badge variant="neutral">{hint.processing_mode}</Badge>
          {hint.applied && (
            <Badge variant="success">
              <CheckCircle2 className="mr-0.5 inline h-3 w-3" /> active
            </Badge>
          )}
          {hint.error && <Badge variant="error">error</Badge>}
        </div>
        {hint.description && (
          <div className="text-slate-600">{hint.description}</div>
        )}
        {hint.applied && hint.result_self_ref && (
          <div className="text-[11px] text-slate-500">
            → {hint.result_self_ref}
            {hint.suppressed_count !== null &&
              ` · replaced ${hint.suppressed_count} original element${
                hint.suppressed_count === 1 ? "" : "s"
              }`}
          </div>
        )}
        {hint.error && (
          <div className="text-[11px] text-red-700">{hint.error}</div>
        )}
      </div>
      <Button
        size="sm"
        variant="danger"
        onClick={onDelete}
        disabled={deleting}
        title="Remove rule — page will be rebuilt without it"
      >
        <Trash2 className="h-3 w-3" />
      </Button>
    </div>
  );
}
