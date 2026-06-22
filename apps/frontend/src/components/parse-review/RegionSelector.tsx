import { Loader2, MousePointer2, Square, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { pageCropUrl, useTaskStatus, type BBox } from "@/api/reparse";
import { useAddRegionHint, regionHintsKeys } from "@/api/region-hints";
import { parseReviewKeys } from "@/api/parse-review";
import { Button } from "@/components/ui/button";
import { useQueryClient } from "@tanstack/react-query";

interface Props {
  documentId: string;
  pageNumber: number;
  /** Page dimensions in PDF points (from parsed.json size). */
  pageWidthPt: number;
  pageHeightPt: number;
  /** PNG image natural pixel size — captured from the loaded <img>. */
  pngWidthPx: number;
  pngHeightPx: number;
  /** Children = the actual <img> for the page. Rendered underneath the overlay. */
  children: React.ReactNode;
}

type Pixels = { x: number; y: number };

const EXPECTED_TYPES = [
  // Auto-detect: VLM classifies the region in Step 1, then runs the
  // kind-specific extraction in Step 2. Listed first as the default for
  // non-expert curators — see specs/phase-1-structured-content auto-detect.
  { value: "auto", label: "🤖 Auto-detect (recommended)", mode: "auto" as const,
    hint: "VLM classifies the region, then extracts. ~2× cost. Fallback to picture if unsure." },
  { value: "paragraph", label: "Paragraph", mode: "ocr_only" as const,
    hint: "regular body text" },
  { value: "table",     label: "Table",     mode: "ocr_only" as const,
    hint: "tabular data (OCR keeps text only)" },
  { value: "section_header", label: "Heading", mode: "ocr_only" as const,
    hint: "section title" },
  { value: "document_index", label: "TOC / Index", mode: "ocr_only" as const,
    hint: "navigation — auto-excluded from chunks" },
  { value: "flowchart", label: "Flowchart",  mode: "vlm_describe" as const,
    hint: "VLM extracts decision tree (conditions → outcomes)" },
  { value: "chart",     label: "Chart",      mode: "vlm_describe" as const,
    hint: "VLM extracts axes/curves/values" },
  { value: "picture",   label: "Picture",    mode: "vlm_describe" as const,
    hint: "VLM describes clinical photo / microscopy" },
  // Structured content kinds (specs/phase-1-structured-content). VLM uses
  // the kind-specific prompt and emits master + N children chunks instead
  // of one narrative chunk. See structured_chunker for the chunking.
  { value: "procedure", label: "Procedure", mode: "vlm_describe" as const,
    hint: "VLM extracts ordered steps (CPR, anesthesia, prep, …)" },
  { value: "matrix",    label: "Matrix",    mode: "vlm_describe" as const,
    hint: "VLM extracts cross-reference cells (drug × drug, etc)" },
  { value: "conditional_dosing", label: "Conditional dosing", mode: "vlm_describe" as const,
    hint: "VLM extracts base dose + modifiers (renal, age, …)" },
  { value: "differential", label: "Differential", mode: "vlm_describe" as const,
    hint: "VLM extracts list of differential diagnoses" },
  { value: "correlation", label: "Correlation", mode: "vlm_describe" as const,
    hint: "VLM extracts trigger → effects (↑/↓ parameters)" },
  { value: "life_cycle", label: "Life cycle", mode: "vlm_describe" as const,
    hint: "VLM extracts parasite/pathogen life cycle (stages, transitions, zoonotic)" },
  { value: "geographic_distribution", label: "Geographic map", mode: "vlm_describe" as const,
    hint: "VLM extracts endemic-areas map (organism × strain × countries)" },
];

/**
 * Drag-to-select overlay on top of the page PNG. On mouseup it pops a
 * type/mode chooser, then enqueues a Celery reparse_region task and
 * polls its status via useTaskStatus.
 *
 * Coordinate model:
 *   - mouse events give CSS pixels relative to the <img>
 *   - we scale to PDF points (BOTTOMLEFT origin) using pngHeightPx/pageHeightPt
 *   - send {l, t, r, b} to the backend
 */
export function RegionSelector({
  documentId,
  pageNumber,
  pageWidthPt,
  pageHeightPt,
  pngWidthPx,
  pngHeightPx,
  children,
}: Props) {
  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const [active, setActive] = useState(false);
  const [start, setStart] = useState<Pixels | null>(null);
  const [end, setEnd] = useState<Pixels | null>(null);
  const [bbox, setBbox] = useState<BBox | null>(null);
  const [showPicker, setShowPicker] = useState(false);

  const qc = useQueryClient();
  const addHint = useAddRegionHint(documentId);
  const [activeTask, setActiveTask] = useState<{
    task_id: string;
    expected_type: string;
  } | null>(null);
  const task = useTaskStatus(
    activeTask ? documentId : undefined,
    activeTask?.task_id,
  );

  // After re-parse task succeeds, refresh parsed-page so the new state
  // renders in the right pane immediately.
  useEffect(() => {
    if (
      activeTask &&
      (task.data?.state === "SUCCESS" || task.data?.state === "FAILURE")
    ) {
      qc.invalidateQueries({
        queryKey: parseReviewKeys.pageParsed(documentId, pageNumber),
      });
      qc.invalidateQueries({
        queryKey: regionHintsKeys.forPage(documentId, pageNumber),
      });
      // Clear after a short delay so user sees the final success toast.
      const t = setTimeout(() => setActiveTask(null), 2500);
      return () => clearTimeout(t);
    }
  }, [task.data?.state, activeTask, qc, documentId, pageNumber]);

  // Reset state when the page changes.
  useEffect(() => {
    setStart(null);
    setEnd(null);
    setBbox(null);
    setShowPicker(false);
    setActiveTask(null);
  }, [pageNumber]);

  const screenToPx = (e: React.MouseEvent): Pixels => {
    const rect = wrapperRef.current!.getBoundingClientRect();
    return {
      x: ((e.clientX - rect.left) / rect.width) * pngWidthPx,
      y: ((e.clientY - rect.top) / rect.height) * pngHeightPx,
    };
  };

  const onMouseDown = (e: React.MouseEvent) => {
    if (!active) return;
    e.preventDefault();
    const p = screenToPx(e);
    setStart(p);
    setEnd(p);
  };
  const onMouseMove = (e: React.MouseEvent) => {
    if (!active || !start) return;
    setEnd(screenToPx(e));
  };
  const onMouseUp = () => {
    if (!active || !start || !end) return;
    // Convert PNG px → PDF pt (BOTTOMLEFT origin: y_pt = h_pt - y_px*scale_y).
    const sx = pageWidthPt / pngWidthPx;
    const sy = pageHeightPt / pngHeightPx;
    const x1 = Math.min(start.x, end.x) * sx;
    const x2 = Math.max(start.x, end.x) * sx;
    const y1 = Math.min(start.y, end.y);
    const y2 = Math.max(start.y, end.y);
    const t_pt = pageHeightPt - y1 * sy; // top in BOTTOMLEFT = larger
    const b_pt = pageHeightPt - y2 * sy;
    const newBbox = { l: x1, t: t_pt, r: x2, b: b_pt };
    // Reject tiny drags (likely accidental clicks).
    if (newBbox.r - newBbox.l < 5 || newBbox.t - newBbox.b < 5) {
      setStart(null);
      setEnd(null);
      return;
    }
    setBbox(newBbox);
    setShowPicker(true);
  };

  const reset = () => {
    setStart(null);
    setEnd(null);
    setBbox(null);
    setShowPicker(false);
    setActiveTask(null);
  };

  const handleSubmit = (
    expected_type: string,
    processing_mode: "auto" | "ocr_only" | "vlm_describe",
  ) => {
    if (!bbox) return;
    addHint.mutate(
      {
        page_number: pageNumber,
        payload: { bbox, expected_type, processing_mode },
      },
      {
        onSuccess: (result) => {
          // Backend persisted the rule AND enqueued the page rebuild —
          // we just poll the task and refresh the parsed view on success.
          setActiveTask({
            task_id: result.task_id,
            expected_type: result.hint.expected_type,
          });
          setShowPicker(false);
          setStart(null);
          setEnd(null);
          setBbox(null);
        },
      },
    );
  };

  // Compute the on-screen rect for the live drag preview.
  let liveRect: { left: number; top: number; width: number; height: number } | null = null;
  if (start && end && wrapperRef.current) {
    const rect = wrapperRef.current.getBoundingClientRect();
    const scaleX = rect.width / pngWidthPx;
    const scaleY = rect.height / pngHeightPx;
    liveRect = {
      left: Math.min(start.x, end.x) * scaleX,
      top: Math.min(start.y, end.y) * scaleY,
      width: Math.abs(end.x - start.x) * scaleX,
      height: Math.abs(end.y - start.y) * scaleY,
    };
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2">
        <Button
          size="sm"
          variant={active ? "danger" : "secondary"}
          onClick={() => {
            setActive((v) => !v);
            if (active) reset();
          }}
        >
          {active ? (
            <>
              <X className="mr-1 h-3 w-3" /> Cancel select
            </>
          ) : (
            <>
              <Square className="mr-1 h-3 w-3" /> Select region
            </>
          )}
        </Button>
        {active && (
          <span className="text-xs text-slate-500">
            <MousePointer2 className="mr-1 inline h-3 w-3" />
            Drag on the page to select a region for re-processing
          </span>
        )}
      </div>

      <div
        ref={wrapperRef}
        className={
          "relative overflow-hidden rounded-md border border-slate-200 " +
          (active ? "cursor-crosshair" : "")
        }
        onMouseDown={onMouseDown}
        onMouseMove={onMouseMove}
        onMouseUp={onMouseUp}
        onMouseLeave={() => {
          if (start) onMouseUp();
        }}
      >
        {children}
        {liveRect && (
          <div
            className="pointer-events-none absolute border-2 border-blue-500 bg-blue-200/30"
            style={{
              left: liveRect.left,
              top: liveRect.top,
              width: liveRect.width,
              height: liveRect.height,
            }}
          />
        )}
      </div>

      {/* Type/mode picker after a region is drawn */}
      {showPicker && bbox && (
        <div className="rounded-md border border-slate-300 bg-white p-3 text-xs shadow-sm">
          <div className="mb-2 flex items-center justify-between">
            <div className="font-medium text-slate-700">
              Selected: l={bbox.l.toFixed(0)} t={bbox.t.toFixed(0)} r=
              {bbox.r.toFixed(0)} b={bbox.b.toFixed(0)} pt
            </div>
            <button
              onClick={reset}
              className="text-slate-500 hover:text-slate-900"
            >
              <X className="h-3 w-3" />
            </button>
          </div>
          <img
            src={pageCropUrl(documentId, pageNumber, bbox)}
            alt="region preview"
            className="mb-2 max-h-32 rounded border border-slate-200"
          />
          <div className="mb-1 text-slate-600">
            What is in this region?
            <span className="ml-2 text-[10px] text-slate-400">
              (rule saved + page rebuilt immediately)
            </span>
          </div>
          <div className="grid grid-cols-3 gap-1">
            {EXPECTED_TYPES.map((opt) => (
              <button
                key={opt.value}
                onClick={() => handleSubmit(opt.value, opt.mode)}
                disabled={addHint.isPending}
                className="rounded border border-slate-300 px-2 py-1.5 text-left hover:bg-slate-100 disabled:opacity-50"
              >
                <div className="flex items-baseline justify-between gap-1">
                  <span className="font-medium">{opt.label}</span>
                  <span className="text-[10px] text-slate-400 font-mono shrink-0">
                    {opt.mode}
                  </span>
                </div>
                <div className="mt-0.5 text-[11px] leading-tight text-slate-600">
                  {opt.hint}
                </div>
              </button>
            ))}
          </div>
          <details className="mt-3 rounded border border-slate-200 bg-slate-50 px-2 py-1.5">
            <summary className="cursor-pointer text-xs font-medium text-slate-700">
              When to pick which type? (tricky cases)
            </summary>
            <ul className="mt-2 space-y-1.5 text-[11px] leading-snug text-slate-700">
              <li>
                <strong>🤖 Auto-detect (default):</strong> The VLM classifies
                what the region contains first, then runs the correct
                extraction prompt. Pick this if you're unsure — falls back to
                Picture (narrative-only) when confidence is low. Costs ~2× per
                region but removes type-picking errors.
              </li>
              <li>
                <strong>Flowchart vs Procedure:</strong> Flowchart has
                IF/THEN branches → discrete outcomes (Group A/B/C).
                Procedure is a strictly ordered sequence of steps (CPR,
                anesthesia induction) without branching.
              </li>
              <li>
                <strong>Flowchart vs Life cycle:</strong> Flowchart =
                clinical decision (what the vet does). Life cycle =
                biological process of an organism (parasite stages,
                transmission routes). Toxocara/Echinococcus diagrams =
                life cycle.
              </li>
              <li>
                <strong>Matrix vs Table:</strong> Matrix is a
                cross-reference grid where each cell carries a
                self-contained fact (drug × drug interaction). Table is
                tabular data with column headers but no row/col logic to
                preserve.
              </li>
              <li>
                <strong>Differential vs Correlation:</strong>{" "}
                Differential is "given symptom X, possible diagnoses are
                A/B/C". Correlation is "given trigger X, parameters
                change as Y↑/Z↓".
              </li>
              <li>
                <strong>Conditional dosing:</strong> Use when the page
                shows a base dose plus modifiers ("at half dose in renal
                insufficiency"). Simple dose tables go under Matrix or
                Table.
              </li>
              <li>
                <strong>Picture:</strong> default for clinical photos,
                microscopy, opaque diagrams without a structured pattern
                above. VLM emits a narrative — no master/children chunks.
              </li>
            </ul>
          </details>
          {addHint.isError && (
            <div className="mt-2 text-red-600">
              {(addHint.error as Error).message}
            </div>
          )}
        </div>
      )}

      {/* Live task progress */}
      {activeTask && task.data && (
        <div className="rounded-md border border-slate-200 bg-slate-50 p-2 text-xs">
          {task.data.state === "PENDING" || task.data.state === "STARTED" ? (
            <span className="flex items-center text-slate-700">
              <Loader2 className="mr-2 h-3 w-3 animate-spin" />
              Rebuilding page with the new {activeTask.expected_type} rule…
            </span>
          ) : task.data.state === "SUCCESS" ? (
            <span className="text-emerald-700">
              ✓ Page rebuilt — applied {task.data.info?.applied ?? "?"} rule
              {task.data.info?.applied === 1 ? "" : "s"}
              {task.data.info?.failed > 0 &&
                ` · ${task.data.info.failed} failed`}
            </span>
          ) : task.data.state === "FAILURE" ? (
            <span className="text-red-600">
              ✗ Rebuild failed: {String(task.data.info)?.slice(0, 200)}
            </span>
          ) : null}
        </div>
      )}
    </div>
  );
}
