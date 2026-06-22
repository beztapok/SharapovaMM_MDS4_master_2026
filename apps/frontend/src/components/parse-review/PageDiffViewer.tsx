import { Ban, ImageOff, Loader2, Maximize2, Minus, Plus } from "lucide-react";
import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { pageImageUrl, usePageParsed } from "@/api/parse-review";
import { useBulkExcludePageElements } from "@/api/page-actions";
import { cn } from "@/lib/utils";
import {
  elementWillBeChunked,
  type ParsedElement,
} from "@/types/parse-review";
import { ContentRoleBadge } from "./ContentRoleBadge";
import {
  DisagreementFilter,
  passesDisagreementFilter,
  type DisagreementFilterValue,
} from "./DisagreementFilter";
import { ElementGroupCard } from "./ElementGroupCard";
import { ElementInclusionToggle } from "./ElementInclusionToggle";
import { ElementReparseButton } from "./ElementReparseButton";
import { ElementTypeSelector } from "./ElementTypeSelector";
import { LLMBadge } from "./LLMBadge";
import { RegionSelector } from "./RegionSelector";

interface PageDiffViewerProps {
  documentId: string;
  pageNumber: number;
}

type RightTab = "markdown" | "raw";

export function PageDiffViewer({ documentId, pageNumber }: PageDiffViewerProps) {
  const { data, isLoading, error } = usePageParsed(documentId, pageNumber);
  const [activeTab, setActiveTab] = useState<RightTab>("raw");

  // Default to the Elements view: reviewers work per-element (role / inclusion
  // overrides, LLM verdicts) far more often than they read the rendered text,
  // so opening straight into Elements saves a click on every page. Reset on
  // page flip so the choice doesn't carry stale state across pages.
  useEffect(() => {
    setActiveTab("raw");
  }, [pageNumber]);

  const elementsCount = data?.elements.length ?? 0;

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <Card>
        <CardHeader>
          <CardTitle>Original page #{pageNumber}</CardTitle>
          <CardDescription>PNG render via pdftoppm</CardDescription>
        </CardHeader>
        <CardContent>
          <PdfImage
            documentId={documentId}
            pageNumber={pageNumber}
            pageWidthPt={data?.page_width_pt ?? null}
            pageHeightPt={data?.page_height_pt ?? null}
          />
        </CardContent>
      </Card>

      <Card className="flex flex-col">
        <CardHeader className="space-y-2">
          <div className="flex items-center gap-1" role="tablist" aria-label="Page view mode">
            <TabButton
              active={activeTab === "markdown"}
              onClick={() => setActiveTab("markdown")}
              testId="tab-parsed-text"
            >
              Parsed text
            </TabButton>
            <TabButton
              active={activeTab === "raw"}
              onClick={() => setActiveTab("raw")}
              testId="tab-elements"
            >
              Elements ({elementsCount})
            </TabButton>
            {data?.ocr_used ? (
              <span className="ml-2 inline-block rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-700">
                OCR used
              </span>
            ) : null}
          </div>
        </CardHeader>
        <CardContent className="flex-1 min-h-0 overflow-hidden">
          {isLoading && (
            <div className="flex h-96 items-center justify-center text-slate-500">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" /> Loading parsed content…
            </div>
          )}
          {error && (
            <div className="text-red-600">Failed to load parsed content.</div>
          )}
          {data &&
            (activeTab === "markdown" ? (
              <MarkdownPane markdown={data.markdown} />
            ) : (
              <RawElementsPane
                documentId={documentId}
                pageNumber={pageNumber}
                elements={data.elements}
              />
            ))}
        </CardContent>
      </Card>
    </div>
  );
}

interface TabButtonProps {
  active: boolean;
  onClick: () => void;
  testId: string;
  children: React.ReactNode;
}

function TabButton({ active, onClick, testId, children }: TabButtonProps) {
  return (
    <button
      role="tab"
      aria-selected={active}
      data-testid={testId}
      onClick={onClick}
      className={cn(
        "rounded-md px-3 py-1.5 text-sm font-medium transition-colors",
        active
          ? "bg-slate-900 text-white"
          : "text-slate-600 hover:bg-slate-100",
      )}
    >
      {children}
    </button>
  );
}

function MarkdownPane({ markdown }: { markdown: string }) {
  return (
    <div className="h-full overflow-auto" data-testid="markdown-pane">
      <article
        className={
          // Phase 1: bare Tailwind classes (no @tailwindcss/typography
          // plugin yet). Style headings, paragraphs, and tables manually
          // so the right pane visually matches the original PDF layout.
          "max-w-none text-sm text-slate-800 [&_h1]:mt-4 [&_h1]:text-base [&_h1]:font-semibold " +
          "[&_h2]:mt-3 [&_h2]:text-sm [&_h2]:font-semibold " +
          "[&_h3]:mt-3 [&_h3]:text-sm [&_h3]:font-semibold [&_p]:my-2 " +
          "[&_table]:my-3 [&_table]:w-full [&_table]:border-collapse [&_table]:text-xs " +
          "[&_th]:border [&_th]:border-slate-300 [&_th]:bg-slate-100 [&_th]:px-2 [&_th]:py-1 [&_th]:text-left [&_th]:font-semibold " +
          "[&_td]:border [&_td]:border-slate-200 [&_td]:px-2 [&_td]:py-1 [&_td]:align-top " +
          "[&_ul]:my-2 [&_ul]:list-disc [&_ul]:pl-5 " +
          "[&_strong]:font-semibold"
        }
      >
        {markdown ? (
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{markdown}</ReactMarkdown>
        ) : (
          <p className="text-slate-500">(No text extracted on this page.)</p>
        )}
      </article>
    </div>
  );
}

interface RawElementsPaneProps {
  documentId: string;
  pageNumber: number;
  elements: ParsedElement[];
}

function RawElementsPane({ documentId, pageNumber, elements }: RawElementsPaneProps) {
  const bulkExclude = useBulkExcludePageElements(documentId);
  // Sprint 4.5: bulkInclusionToggle removed with the "Accept all LLM" button.
  const includedCount = elements.filter(elementWillBeChunked).length;

  // Phase 5 Sprint 4.5 pivot — filter shifted to «what kind of attention
  // is needed». LLM-authoritative model: most verdicts auto-applied by
  // chunker; curator only reviews low-conf or overrides.
  const [llmFilter, setLlmFilter] = useState<DisagreementFilterValue>("all");

  // Sprint 4.5 removed bulkAcceptCandidates — LLM verdicts auto-apply now,
  // explicit "Accept all" becomes redundant. Curator overrides per-element
  // via existing ElementInclusionToggle / ElementTypeSelector.

  const hasLLMVerdicts = elements.some((el) => el.llm_role);

  if (elements.length === 0) {
    return (
      <div className="text-sm text-slate-500" data-testid="raw-pane">
        No elements were extracted from this page.
      </div>
    );
  }

  const handleExcludeAll = () => {
    if (includedCount === 0) return;
    const msg = `Exclude all ${elements.length} elements on this page from the knowledge base?`;
    if (!window.confirm(msg)) return;
    bulkExclude.mutate({
      page_number: pageNumber,
      element_indices: elements.map((e) => e.element_index),
    });
  };

  // Sprint 4.5 pivot — removed `handleAcceptAllLLM`. LLM auto-applies at
  // chunking time via `apply_llm_overlays_inplace`, no explicit accept
  // needed. Curator overrides via existing per-element toggle controls.

  const grouped = groupElementsByListGroup(elements);
  const filteredGrouped = grouped.filter((entry) => {
    if (entry.kind === "group") {
      // Show group if any member passes filter, so curators don't lose
      // a group container when filtering.
      return entry.members.some((m) => passesDisagreementFilter(llmFilter, m));
    }
    return passesDisagreementFilter(llmFilter, entry.element);
  });

  // Section grouping: tie a heading to the text beneath it so the reviewer
  // can verify the markup the way the chunker will use it (heading + its body
  // → one chunk). A heading is a Docling element whose label is a *_header —
  // the same signal the chunker keys on. The accent is a continuous left bar:
  // solid on the heading row, light on the body rows under it, resetting when
  // the next heading opens a new section.
  let sectionOpen = false;
  const annotated = filteredGrouped.map((entry) => {
    const isHeading =
      entry.kind === "element" &&
      !!entry.element.label?.toLowerCase().includes("header");
    if (isHeading) sectionOpen = true;
    return { entry, isHeading, inSection: sectionOpen };
  });

  return (
    <div className="flex h-full flex-col" data-testid="raw-pane">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2">
        <span className="text-xs text-slate-500">
          {includedCount} of {elements.length} will go to the knowledge base
        </span>
        <div className="flex flex-wrap items-center gap-2">
          {hasLLMVerdicts && (
            <DisagreementFilter value={llmFilter} onChange={setLlmFilter} />
          )}
          {/* Sprint 4.5 pivot: removed "Accept all LLM" button — LLM
              auto-applies at chunking time, no curator click needed. */}
          <Button
            variant="outline"
            size="sm"
            onClick={handleExcludeAll}
            disabled={bulkExclude.isPending || includedCount === 0}
            title="Mark every element on this page as excluded"
            data-testid="bulk-exclude-all"
          >
            <Ban className="h-4 w-4" />
            Exclude all
          </Button>
        </div>
      </div>
      <ul className="flex-1 overflow-auto">
        {annotated.map(({ entry, isHeading, inSection }) => {
          // Section-grouping accent: a continuous left bar tying a heading to
          // the body rows beneath it (solid on the heading, light on the body).
          const sectionClass = isHeading
            ? "border-l-[3px] border-indigo-400"
            : inSection
              ? "border-l-[3px] border-indigo-200"
              : "";
          if (entry.kind === "group") {
            return (
              <ElementGroupCard
                key={`group-${entry.groupRef}`}
                documentId={documentId}
                pageNumber={pageNumber}
                groupRef={entry.groupRef}
                members={entry.members}
                className={cn(sectionClass, inSection && "ml-0 pl-2")}
              />
            );
          }
          const el = entry.element;
          // LLM disagreement / low-confidence is shown as a subtle background
          // tint; the left border is reserved for the section accent above.
          const llmTint = el.llm_needs_review
            ? "bg-red-50/50"
            : el.llm_disagrees_with_heuristic
              ? "bg-amber-50/50"
              : "";
          return (
            <li
              key={el.element_index}
              className={cn(
                "flex items-start gap-3 border-b border-slate-100 py-2 text-sm",
                sectionClass,
                inSection && !isHeading && "pl-3",
                llmTint,
              )}
            >
              <ElementInclusionToggle
                documentId={documentId}
                pageNumber={pageNumber}
                element={el}
              />
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  {isHeading && (
                    <span
                      className="rounded bg-indigo-100 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-indigo-700"
                      title="Heading — the text below, up to the next heading, belongs to this section and is kept together"
                    >
                      Section heading
                    </span>
                  )}
                  <ContentRoleBadge
                    role={el.content_role}
                    confidence={el.content_role_confidence}
                    reason={el.content_role_reason}
                  />
                  <LLMBadge
                    llmRole={el.llm_role}
                    llmConfidence={el.llm_confidence}
                    llmReason={el.llm_reason}
                    llmDisagreesWithHeuristic={el.llm_disagrees_with_heuristic}
                    llmNeedsReview={el.llm_needs_review}
                    llmAutoApplied={el.llm_auto_applied}
                    heuristicRole={el.content_role}
                  />
                  <ElementTypeSelector
                    documentId={documentId}
                    pageNumber={pageNumber}
                    element={el}
                  />
                  <ElementReparseButton
                    documentId={documentId}
                    pageNumber={pageNumber}
                    element={el}
                  />
                  {/* Sprint 4.5 pivot: AcceptLLMButton removed — LLM
                      auto-applies via chunker overlay. Curator overrides
                      through ElementInclusionToggle + ElementTypeSelector. */}
                </div>
                <p
                  className={cn(
                    "whitespace-pre-wrap break-words text-slate-800",
                    isHeading && "font-semibold text-slate-900",
                  )}
                >
                  {el.text || (
                    <span className="italic text-slate-400">(empty)</span>
                  )}
                </p>
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

const ZOOM_MIN = 0.5;
const ZOOM_MAX = 4;
const ZOOM_STEP = 1.2;

function clampZoom(z: number): number {
  return Math.min(Math.max(z, ZOOM_MIN), ZOOM_MAX);
}

function PdfImage({
  documentId,
  pageNumber,
  pageWidthPt,
  pageHeightPt,
}: {
  documentId: string;
  pageNumber: number;
  pageWidthPt: number | null;
  pageHeightPt: number | null;
}) {
  const url = pageImageUrl(documentId, pageNumber);
  // Reset state when the page changes — otherwise an earlier failed page
  // sticks the placeholder on a later working page.
  const [state, setState] = useState<"loading" | "ok" | "error">("loading");
  const [natural, setNatural] = useState<{ w: number; h: number } | null>(null);
  const [zoom, setZoom] = useState(1);

  useEffect(() => {
    setState("loading");
    setNatural(null);
    setZoom(1); // start every page at fit
  }, [url]);

  const img = (
    <img
      // key forces a fresh load on URL change — avoids stale src attribute
      key={url}
      src={url}
      alt={`Page ${pageNumber}`}
      onLoad={(e) => {
        const t = e.currentTarget;
        setNatural({ w: t.naturalWidth, h: t.naturalHeight });
        setState("ok");
      }}
      onError={() => setState("error")}
      className={"block w-full select-none " + (state === "ok" ? "" : "hidden")}
      draggable={false}
    />
  );

  // Region selection requires both page-pt dimensions (from parsed.json) and
  // PNG natural pixel size. Without either, fall back to the plain viewer.
  const canSelectRegion =
    state === "ok" && pageWidthPt && pageHeightPt && natural;

  // Ctrl + wheel zoom on the scroll container — preventDefault stops the
  // browser from zooming the whole page.
  const onWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    if (!(e.ctrlKey || e.metaKey)) return;
    e.preventDefault();
    setZoom((z) => clampZoom(e.deltaY < 0 ? z * ZOOM_STEP : z / ZOOM_STEP));
  };

  return (
    <div className="space-y-2">
      <ZoomToolbar
        zoom={zoom}
        canZoom={state === "ok"}
        onZoomOut={() => setZoom((z) => clampZoom(z / ZOOM_STEP))}
        onZoomIn={() => setZoom((z) => clampZoom(z * ZOOM_STEP))}
        onFit={() => setZoom(1)}
      />
      <div
        className="relative overflow-auto rounded-md border border-slate-200 bg-white"
        onWheel={onWheel}
      >
        {/* IMG must stay mounted always so its onLoad can flip state to "ok".
            Otherwise we'd deadlock: state=loading keeps the IMG off the DOM,
            and onLoad never fires. The placeholder layers float above. */}
        <div
          style={{ width: state === "ok" ? `${zoom * 100}%` : "100%" }}
          className="origin-top-left"
        >
          {canSelectRegion ? (
            <RegionSelector
              documentId={documentId}
              pageNumber={pageNumber}
              pageWidthPt={pageWidthPt!}
              pageHeightPt={pageHeightPt!}
              pngWidthPx={natural!.w}
              pngHeightPx={natural!.h}
            >
              {img}
            </RegionSelector>
          ) : (
            img
          )}
        </div>

        {state === "loading" && (
          <div className="absolute inset-0 flex h-96 items-center justify-center bg-slate-50 text-slate-400">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" /> Loading PNG…
          </div>
        )}
        {state === "error" && (
          <div className="absolute inset-0 flex h-96 flex-col items-center justify-center gap-1 bg-slate-50 text-slate-400">
            <ImageOff className="h-8 w-8" />
            <div className="text-sm">Page image not available yet.</div>
            <div className="text-xs">Worker may still be rendering PNG previews.</div>
          </div>
        )}
      </div>
    </div>
  );
}

interface ZoomToolbarProps {
  zoom: number;
  canZoom: boolean;
  onZoomOut: () => void;
  onZoomIn: () => void;
  onFit: () => void;
}

function ZoomToolbar({
  zoom,
  canZoom,
  onZoomOut,
  onZoomIn,
  onFit,
}: ZoomToolbarProps) {
  return (
    <div
      className="flex items-center gap-1 text-xs text-slate-600"
      data-testid="zoom-toolbar"
    >
      <Button
        variant="outline"
        size="sm"
        disabled={!canZoom || zoom <= ZOOM_MIN + 0.01}
        onClick={onZoomOut}
        title="Zoom out (Ctrl + scroll down)"
      >
        <Minus className="h-3.5 w-3.5" />
      </Button>
      <span className="w-12 text-center font-mono tabular-nums">
        {Math.round(zoom * 100)}%
      </span>
      <Button
        variant="outline"
        size="sm"
        disabled={!canZoom || zoom >= ZOOM_MAX - 0.01}
        onClick={onZoomIn}
        title="Zoom in (Ctrl + scroll up)"
      >
        <Plus className="h-3.5 w-3.5" />
      </Button>
      <Button
        variant="ghost"
        size="sm"
        disabled={!canZoom}
        onClick={onFit}
        title="Fit page to width"
      >
        <Maximize2 className="mr-1 h-3.5 w-3.5" />
        Fit
      </Button>
      <span className="ml-2 hidden text-slate-400 lg:inline">
        · Ctrl + scroll to zoom
      </span>
    </div>
  );
}


// FR (2026-05-24): Walk the per-page element list and collapse runs of
// consecutive items with the same ``group_ref`` (Docling list-group) into
// one GroupCard entry. Non-grouped items keep their own slot. Runs must be
// CONSECUTIVE — if a paragraph or heading sits between two same-group
// items, the run is broken (defensive; Docling's walker output preserves
// reading order so this is a sanity guard, not a real-world scenario).
type ElementListEntry =
  | { kind: "element"; element: ParsedElement }
  | { kind: "group"; groupRef: string; members: ParsedElement[] };

function groupElementsByListGroup(els: ParsedElement[]): ElementListEntry[] {
  const out: ElementListEntry[] = [];
  let i = 0;
  while (i < els.length) {
    const el = els[i];
    const gref = el.group_ref;
    if (!gref) {
      out.push({ kind: "element", element: el });
      i += 1;
      continue;
    }
    // Greedy: collect all consecutive elements with the same group_ref.
    const members: ParsedElement[] = [];
    while (i < els.length && els[i].group_ref === gref) {
      members.push(els[i]);
      i += 1;
    }
    if (members.length === 1) {
      // A single-item "group" — render as a plain element row; no card
      // overhead for a list of one (matches the existing behaviour).
      out.push({ kind: "element", element: members[0] });
    } else {
      out.push({ kind: "group", groupRef: gref, members });
    }
  }
  return out;
}
