import { Ban, Check, ChevronDown, ChevronRight, ListTree, Loader2 } from "lucide-react";
import { useState } from "react";
import {
  useOverrideElementType,
  useToggleElementInclusion,
} from "@/api/element-overrides";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  DOCLING_LABEL_GROUPS,
  type DoclingLabel,
  type ParsedElement,
  elementWillBeChunked,
} from "@/types/parse-review";
import { ContentRoleBadge } from "./ContentRoleBadge";
import { ElementInclusionToggle } from "./ElementInclusionToggle";
import { ElementTypeSelector } from "./ElementTypeSelector";

interface Props {
  documentId: string;
  pageNumber: number;
  members: ParsedElement[];
  /** Docling group self_ref, e.g. ``"#/groups/20"`` — also used as React key. */
  groupRef: string;
  /** Extra classes for the root <li> — used by the section-grouping accent. */
  className?: string;
}

/**
 * UC2.2 (2026-05-24): groups consecutive Docling-list bullets into a single
 * collapsible card. Curator hits ONE "Include all" / "Exclude all" or one
 * type override instead of tapping each bullet individually.
 *
 * Backend support: ``build_page_view`` emits ``group_ref`` on each member
 * (via the side-mapping from ``parsed.groups[N].children`` for groups whose
 * label is "list"); PageDiffViewer collects consecutive same-group_ref
 * elements and renders this component.
 *
 * Batch operations: re-uses ``useToggleElementInclusion`` and
 * ``useOverrideElementType`` per member via Promise.all. There's no
 * dedicated batch endpoint — the UI just fires N PATCH requests in
 * parallel. For typical groups (3-6 bullets) this completes well under
 * the request roundtrip we'd save with a batch endpoint.
 */
export function ElementGroupCard({
  documentId,
  pageNumber,
  members,
  groupRef,
  className,
}: Props) {
  // Expanded by default so the curator sees every bullet's full recognised
  // text — the collapsed preview truncates and hides items, which hides how
  // the OCR/parser actually read the list. Curator can still collapse.
  const [expanded, setExpanded] = useState(true);
  const [typeMenuOpen, setTypeMenuOpen] = useState(false);

  const toggleInclusion = useToggleElementInclusion(documentId);
  const overrideType = useOverrideElementType(documentId);
  const isPending = toggleInclusion.isPending || overrideType.isPending;

  const includedCount = members.filter(elementWillBeChunked).length;
  const allIncluded = includedCount === members.length;
  const allExcluded = includedCount === 0;

  const commonLabel =
    members.every((m) => m.label === members[0].label) ? members[0].label : null;
  const commonRole = members.every(
    (m) => (m.content_role ?? null) === (members[0].content_role ?? null),
  )
    ? members[0].content_role
    : null;

  const handleBatchInclusion = async (include: boolean) => {
    // Fire N requests in parallel — typical lists are 3-8 bullets, well
    // within the browser's parallel-request budget.
    await Promise.all(
      members.map((m) =>
        toggleInclusion.mutateAsync({
          page_number: pageNumber,
          element_index: m.element_index,
          payload: { include_in_chunks: include },
        }),
      ),
    );
  };

  const handleBatchTypeOverride = async (label: DoclingLabel) => {
    if (commonLabel && label === commonLabel) {
      setTypeMenuOpen(false);
      return;
    }
    await Promise.all(
      members.map((m) =>
        overrideType.mutateAsync({
          page_number: pageNumber,
          element_index: m.element_index,
          payload: { new_label: label, reason: "group type override" },
        }),
      ),
    );
    setTypeMenuOpen(false);
  };

  return (
    <li className={cn("border-2 border-indigo-200 bg-indigo-50/40 rounded-md p-3", className)}>
      {/* Header row */}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="inline-flex items-center gap-1 text-sm font-medium text-indigo-900 hover:text-indigo-700"
          aria-expanded={expanded}
          aria-label={
            expanded ? "Collapse bullet list" : "Expand bullet list"
          }
        >
          {expanded ? (
            <ChevronDown className="h-4 w-4" />
          ) : (
            <ChevronRight className="h-4 w-4" />
          )}
          <ListTree className="h-4 w-4" />
          Bulleted list ({members.length} item{members.length === 1 ? "" : "s"})
        </button>

        <span className="text-[11px] text-slate-500">
          {includedCount} of {members.length} included
        </span>

        {commonRole && (
          <ContentRoleBadge
            role={commonRole}
            confidence={null}
            reason="all members share this role"
          />
        )}

        <span className="text-[10px] font-mono text-slate-400" title={groupRef}>
          {groupRef}
        </span>
      </div>

      {/* Batch actions row */}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          variant="outline"
          onClick={() => handleBatchInclusion(true)}
          disabled={isPending || allIncluded}
          title="Include every bullet in chunking"
        >
          {isPending ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Check className="h-3.5 w-3.5" />
          )}
          Include all
        </Button>
        <Button
          size="sm"
          variant="outline"
          onClick={() => handleBatchInclusion(false)}
          disabled={isPending || allExcluded}
          title="Exclude every bullet from chunking"
        >
          {isPending ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Ban className="h-3.5 w-3.5" />
          )}
          Exclude all
        </Button>

        <div className="relative inline-block">
          <Button
            size="sm"
            variant="outline"
            onClick={() => setTypeMenuOpen((v) => !v)}
            disabled={isPending}
            title="Apply a single type to every member"
          >
            Set type for all
            <ChevronDown className="ml-1 h-3 w-3" />
          </Button>
          {typeMenuOpen && (
            <div className="absolute left-0 top-8 z-20 w-72 rounded-md border border-slate-200 bg-white p-2 shadow-lg text-xs">
              <div className="mb-2 text-[11px] font-medium text-slate-600">
                Set type for all {members.length} bullets
              </div>
              {DOCLING_LABEL_GROUPS.map((group) => (
                <div key={group.label} className="mb-2">
                  <div className="px-1 text-[10px] uppercase tracking-wide text-slate-400">
                    {group.label}
                  </div>
                  <div className="grid grid-cols-2 gap-0.5">
                    {group.values.map((label) => (
                      <button
                        key={label}
                        onClick={() => handleBatchTypeOverride(label)}
                        disabled={isPending}
                        className={cn(
                          "flex items-center justify-between rounded px-2 py-1 text-left font-mono text-[11px] hover:bg-slate-100",
                          commonLabel && label === commonLabel
                            ? "bg-amber-50 text-amber-900"
                            : "text-slate-700",
                          isPending && "opacity-50",
                        )}
                      >
                        <span>{label}</span>
                        {commonLabel && label === commonLabel && (
                          <Check className="h-3 w-3" />
                        )}
                      </button>
                    ))}
                  </div>
                </div>
              ))}
              <button
                onClick={() => setTypeMenuOpen(false)}
                className="mt-2 w-full rounded bg-slate-100 px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-200"
              >
                Cancel
              </button>
            </div>
          )}
        </div>
      </div>

      {/* Collapsed preview — show first 2 bullets when collapsed */}
      {!expanded && (
        <ul className="mt-2 space-y-0.5">
          {members.slice(0, 2).map((m) => (
            <li
              key={m.element_index}
              className="truncate text-xs text-slate-600"
            >
              <span className="text-slate-400">•</span> {m.text}
            </li>
          ))}
          {members.length > 2 && (
            <li className="text-xs italic text-slate-400">
              and {members.length - 2} more…
            </li>
          )}
        </ul>
      )}

      {/* Expanded: full member list with individual toggles */}
      {expanded && (
        <ul className="mt-2 divide-y divide-indigo-100 border-t border-indigo-100 pt-2">
          {members.map((m) => (
            <li
              key={m.element_index}
              className="flex items-start gap-3 py-2 text-sm"
            >
              <ElementInclusionToggle
                documentId={documentId}
                pageNumber={pageNumber}
                element={m}
              />
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <ContentRoleBadge
                    role={m.content_role}
                    confidence={m.content_role_confidence}
                    reason={m.content_role_reason}
                  />
                  <ElementTypeSelector
                    documentId={documentId}
                    pageNumber={pageNumber}
                    element={m}
                  />
                </div>
                <p className="whitespace-pre-wrap break-words text-slate-800">
                  {m.text || (
                    <span className="italic text-slate-400">(empty)</span>
                  )}
                </p>
              </div>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}
