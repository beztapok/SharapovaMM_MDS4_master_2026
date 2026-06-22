import { Check, ChevronDown, Loader2 } from "lucide-react";
import { useState } from "react";
import { useOverrideElementType } from "@/api/element-overrides";
import { Button } from "@/components/ui/button";
import {
  DOCLING_LABEL_GROUPS,
  type DoclingLabel,
  type ParsedElement,
} from "@/types/parse-review";

interface Props {
  documentId: string;
  pageNumber: number;
  element: ParsedElement;
}

/**
 * Inline dropdown to change a parsed element's Docling label.
 * Sits next to the element badge in the "Raw elements" list.
 *
 * The active label is shown as a button; clicking expands a grouped menu.
 * Optional "create rule" checkbox surfaces in a small popover below.
 */
export function ElementTypeSelector({ documentId, pageNumber, element }: Props) {
  const [open, setOpen] = useState(false);
  const [createRule, setCreateRule] = useState(false);
  const [reason, setReason] = useState("");
  const mutation = useOverrideElementType(documentId);

  const handlePick = (label: DoclingLabel) => {
    if (label === element.label) {
      setOpen(false);
      return;
    }
    mutation.mutate(
      {
        page_number: pageNumber,
        element_index: element.element_index,
        payload: {
          new_label: label,
          reason,
          create_correction_rule: createRule,
        },
      },
      {
        onSuccess: () => {
          setOpen(false);
          setReason("");
          setCreateRule(false);
        },
      },
    );
  };

  return (
    <div className="relative inline-block">
      <Button
        size="sm"
        variant="ghost"
        className="h-5 px-1 py-0 text-[10px] font-mono uppercase text-slate-500 hover:text-slate-900"
        onClick={() => setOpen((v) => !v)}
        disabled={mutation.isPending}
      >
        [{element.label}]
        {mutation.isPending ? (
          <Loader2 className="ml-1 h-3 w-3 animate-spin" />
        ) : (
          <ChevronDown className="ml-0.5 h-3 w-3" />
        )}
      </Button>

      {open && (
        <div className="absolute left-0 top-6 z-20 w-72 rounded-md border border-slate-200 bg-white p-2 shadow-lg text-xs">
          <div className="mb-2 text-[11px] font-medium text-slate-600">
            Change element type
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
                    onClick={() => handlePick(label)}
                    className={
                      "flex items-center justify-between rounded px-2 py-1 text-left font-mono text-[11px] hover:bg-slate-100 " +
                      (label === element.label
                        ? "bg-amber-50 text-amber-900"
                        : "text-slate-700")
                    }
                  >
                    <span>{label}</span>
                    {label === element.label && <Check className="h-3 w-3" />}
                  </button>
                ))}
              </div>
            </div>
          ))}

          <div className="mt-2 space-y-2 border-t border-slate-200 pt-2">
            <label className="flex items-center gap-1.5 text-[11px] text-slate-700">
              <input
                type="checkbox"
                checked={createRule}
                onChange={(e) => setCreateRule(e.target.checked)}
                className="h-3 w-3"
              />
              Create correction rule (auto-apply on future docs)
            </label>
            <input
              type="text"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="reason (optional)"
              className="w-full rounded border border-slate-300 px-2 py-1 text-[11px]"
            />
          </div>

          {mutation.error && (
            <div className="mt-2 text-[11px] text-red-600">
              {(mutation.error as Error).message}
            </div>
          )}

          <button
            onClick={() => setOpen(false)}
            className="mt-2 w-full rounded bg-slate-100 px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-200"
          >
            Cancel
          </button>
        </div>
      )}
    </div>
  );
}
