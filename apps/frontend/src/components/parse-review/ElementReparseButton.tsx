import { Check, Loader2, RotateCw } from "lucide-react";
import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useAddRegionHint, regionHintsKeys } from "@/api/region-hints";
import { useTaskStatus } from "@/api/reparse";
import { parseReviewKeys } from "@/api/parse-review";
import type { ParsedElement } from "@/types/parse-review";

interface Props {
  documentId: string;
  pageNumber: number;
  element: ParsedElement;
}

/**
 * Per-element re-parse: same flow as RegionSelector but uses the element's
 * own bbox so the reviewer doesn't draw. One click → rule saved → page
 * rebuilt → user sees the new state.
 */
const TYPES = [
  // Auto-detect listed first as default — VLM classifies, then extracts.
  { value: "auto", label: "🤖 Auto-detect", mode: "auto" as const },
  { value: "paragraph", label: "Paragraph", mode: "ocr_only" as const },
  { value: "table",     label: "Table",     mode: "ocr_only" as const },
  { value: "section_header", label: "Heading", mode: "ocr_only" as const },
  { value: "document_index", label: "TOC / Index", mode: "ocr_only" as const },
  { value: "flowchart", label: "Flowchart",  mode: "vlm_describe" as const },
  { value: "chart",     label: "Chart",      mode: "vlm_describe" as const },
  { value: "picture",   label: "Picture",    mode: "vlm_describe" as const },
  // Structured content kinds — same VLM mode, kind-specific prompt + chunker.
  { value: "procedure", label: "Procedure", mode: "vlm_describe" as const },
  { value: "matrix",    label: "Matrix",    mode: "vlm_describe" as const },
  { value: "conditional_dosing", label: "Cond. dosing", mode: "vlm_describe" as const },
  { value: "differential", label: "Differential", mode: "vlm_describe" as const },
  { value: "correlation", label: "Correlation", mode: "vlm_describe" as const },
  { value: "life_cycle", label: "Life cycle", mode: "vlm_describe" as const },
  { value: "geographic_distribution", label: "Geo map", mode: "vlm_describe" as const },
];

export function ElementReparseButton({ documentId, pageNumber, element }: Props) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  // Visible outcome of the last re-parse so the action never feels like a
  // "click into the void": updated = content was re-extracted, nochange = the
  // region produced no usable/changed text, failed = the task errored.
  const [outcome, setOutcome] = useState<
    null | "updated" | "nochange" | "failed"
  >(null);
  const addHint = useAddRegionHint(documentId);
  const [taskId, setTaskId] = useState<string | null>(null);
  const task = useTaskStatus(taskId ? documentId : undefined, taskId ?? undefined);

  useEffect(() => {
    if (taskId && (task.data?.state === "SUCCESS" || task.data?.state === "FAILURE")) {
      qc.invalidateQueries({
        queryKey: parseReviewKeys.pageParsed(documentId, pageNumber),
      });
      qc.invalidateQueries({
        queryKey: regionHintsKeys.forPage(documentId, pageNumber),
      });
      // The task is `apply_region_hints`; its info carries applied/failed
      // counts. applied ≥ 1 → the element was re-extracted; applied 0 on
      // SUCCESS → the region yielded nothing new (e.g. empty OCR text).
      const applied = Number(task.data?.info?.applied ?? 0);
      if (task.data?.state === "FAILURE") {
        setOutcome("failed");
      } else {
        setOutcome(applied >= 1 ? "updated" : "nochange");
      }
      const t = setTimeout(() => {
        setTaskId(null);
        setOutcome(null);
      }, 4000);
      return () => clearTimeout(t);
    }
  }, [task.data?.state, task.data?.info, taskId, qc, documentId, pageNumber]);

  if (!element.bbox) return null;

  const handlePick = (
    expected_type: string,
    mode: "ocr_only" | "vlm_describe" | "auto",
  ) => {
    addHint.mutate(
      {
        page_number: pageNumber,
        payload: {
          bbox: element.bbox!,
          expected_type,
          processing_mode: mode,
          description: `Re-parse element idx=${element.element_index} (${element.label})`,
        },
      },
      {
        onSuccess: (result) => {
          setTaskId(result.task_id);
          setOpen(false);
        },
      },
    );
  };

  const inFlight =
    addHint.isPending ||
    (task.data && (task.data.state === "PENDING" || task.data.state === "STARTED"));

  return (
    <div className="relative inline-flex items-center gap-1">
      <button
        onClick={() => setOpen((v) => !v)}
        disabled={Boolean(inFlight)}
        title="Re-recognise this element — re-run OCR (text) or the vision model (image/diagram) on this region if the parser read it wrong"
        className="inline-flex h-5 items-center rounded px-1 text-[10px] text-slate-500 hover:bg-slate-100 hover:text-slate-900 disabled:opacity-50"
      >
        <RotateCw className="h-3 w-3" />
      </button>

      {/* Visible result so the action is never silent. */}
      {inFlight ? (
        <span className="inline-flex items-center gap-1 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
          <Loader2 className="h-3 w-3 animate-spin" /> Re-parsing…
        </span>
      ) : outcome === "updated" ? (
        <span className="inline-flex items-center gap-1 rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700">
          <Check className="h-3 w-3" /> Updated
        </span>
      ) : outcome === "nochange" ? (
        <span
          className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-500"
          title="The re-parse ran but the region produced no new text (e.g. empty or identical OCR result)."
        >
          No change
        </span>
      ) : outcome === "failed" ? (
        <span className="rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-medium text-red-700">
          Re-parse failed
        </span>
      ) : null}

      {open && (
        <div className="absolute right-0 top-6 z-20 w-56 rounded-md border border-slate-200 bg-white p-2 shadow-lg text-xs">
          <div className="mb-1 text-[11px] font-medium text-slate-700">
            Re-parse as…
          </div>
          <div className="space-y-0.5">
            {TYPES.map((t) => (
              <button
                key={t.value}
                onClick={() => handlePick(t.value, t.mode)}
                className="block w-full rounded px-2 py-1 text-left hover:bg-slate-100"
              >
                <span className="font-medium">{t.label}</span>
                <span className="ml-1 text-[10px] text-slate-500 font-mono">
                  {t.mode}
                </span>
              </button>
            ))}
          </div>
          <button
            onClick={() => setOpen(false)}
            className="mt-1 w-full rounded bg-slate-100 px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-200"
          >
            Cancel
          </button>
        </div>
      )}
    </div>
  );
}
