import { Check, Loader2, X } from "lucide-react";
import { useToggleElementInclusion } from "@/api/element-overrides";
import { cn } from "@/lib/utils";
import { elementWillBeChunked, type ParsedElement } from "@/types/parse-review";

interface Props {
  documentId: string;
  pageNumber: number;
  element: ParsedElement;
}

/**
 * Explicit Include / Exclude toggle for one element.
 * Clear two-state button: green = goes into chunks, slate = excluded.
 * Amber ring marks a manual override (vs. classifier default).
 */
export function ElementInclusionToggle({ documentId, pageNumber, element }: Props) {
  const willChunk = elementWillBeChunked(element);
  const hasOverride =
    element.reviewer_include_in_chunks !== null &&
    element.reviewer_include_in_chunks !== undefined;
  const mutation = useToggleElementInclusion(documentId);

  const handleToggle = () => {
    mutation.mutate({
      page_number: pageNumber,
      element_index: element.element_index,
      payload: { include_in_chunks: !willChunk },
    });
  };

  const title = hasOverride
    ? willChunk
      ? "Manually included — click to exclude"
      : "Manually excluded — click to include"
    : willChunk
      ? `Included by default (role: ${element.content_role ?? "?"}) — click to exclude`
      : `Excluded by default (role: ${element.content_role ?? "?"}) — click to include`;

  const label = willChunk ? "Include" : "Exclude";
  const Icon = mutation.isPending ? Loader2 : willChunk ? Check : X;

  return (
    <button
      onClick={handleToggle}
      disabled={mutation.isPending}
      title={title}
      aria-pressed={willChunk}
      className={cn(
        "inline-flex w-24 shrink-0 items-center justify-center gap-1 rounded-md border px-2 py-1 text-xs font-medium transition-colors",
        willChunk
          ? "border-emerald-300 bg-emerald-100 text-emerald-800 hover:bg-emerald-200"
          : "border-slate-300 bg-slate-100 text-slate-600 hover:bg-slate-200",
        mutation.isPending && "opacity-60",
        hasOverride && "ring-2 ring-amber-400 ring-offset-1",
      )}
    >
      <Icon className={cn("h-3.5 w-3.5", mutation.isPending && "animate-spin")} />
      {label}
    </button>
  );
}
