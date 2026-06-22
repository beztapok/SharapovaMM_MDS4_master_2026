import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useForceRunLLMCurator } from "@/api/llm-curator";
import {
  FORCE_RUN_CONFIRMATION_TEXT,
  type CostEstimate,
} from "@/types/llm-curator";

interface ForceRunModalProps {
  documentId: string | undefined;
  estimate: CostEstimate | null | undefined;
  open: boolean;
  onClose: () => void;
}

/**
 * Phase 5 UC5-8 — explicit force-run confirmation modal.
 *
 * Only opens for red-tier documents (caller checks tier before mount).
 * Shows the live estimate + the absolute $50 ceiling + an exact-match
 * confirmation field. Submit button stays disabled until the typed
 * text matches FORCE_RUN_CONFIRMATION_TEXT exactly.
 *
 * On submit, posts to ``/llm-curator/force-run``. Backend re-validates
 * confirmation text + tier before recording the force-run timestamp.
 */
export function ForceRunModal({
  documentId,
  estimate,
  open,
  onClose,
}: ForceRunModalProps) {
  const [typed, setTyped] = useState("");
  const forceRun = useForceRunLLMCurator(documentId);

  const matches = typed === FORCE_RUN_CONFIRMATION_TEXT;
  const submitting = forceRun.isPending;

  const handleSubmit = async () => {
    if (!estimate || !matches) return;
    try {
      await forceRun.mutateAsync({
        acknowledged_estimate_usd: estimate.estimate_usd,
        confirmation_text: typed,
      });
      setTyped("");
      onClose();
    } catch {
      // Error is surfaced via forceRun.error below; modal stays open
      // so the curator can retry or cancel.
    }
  };

  return (
    <Dialog
      open={open}
      onClose={() => {
        if (!submitting) {
          setTyped("");
          onClose();
        }
      }}
      title="Run LLM curator anyway"
      description="This document exceeds the auto-run cost threshold."
      size="md"
    >
      <div className="space-y-4 text-sm text-slate-700">
        <div className="rounded-md border border-amber-200 bg-amber-50 p-3 text-amber-900">
          <p className="font-medium">Cost preview</p>
          <ul className="mt-2 space-y-1 font-mono text-xs">
            <li>
              Estimate: ${estimate?.estimate_usd.toFixed(2) ?? "—"} for{" "}
              {estimate?.pages ?? "?"} pages
            </li>
            <li>
              Absolute ceiling during run: <strong>$50.00</strong> — task
              auto-aborts on hit.
            </li>
          </ul>
        </div>

        <div>
          <label className="text-xs font-medium text-slate-600">
            Type the confirmation sentence to enable the button:
          </label>
          <p className="mt-1 select-all rounded border border-slate-200 bg-slate-50 px-2 py-1 font-mono text-xs text-slate-700">
            {FORCE_RUN_CONFIRMATION_TEXT}
          </p>
          <Input
            className="mt-2 font-mono text-xs"
            placeholder="Type the sentence above…"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            disabled={submitting}
            aria-label="Force-run confirmation"
          />
        </div>

        {forceRun.error && (
          <div className="rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            Force-run rejected: {String(forceRun.error)}
          </div>
        )}

        <div className="flex items-center justify-end gap-2 pt-2">
          <Button
            variant="ghost"
            onClick={() => {
              setTyped("");
              onClose();
            }}
            disabled={submitting}
          >
            Cancel
          </Button>
          <Button
            variant="danger"
            disabled={!matches || submitting || !estimate}
            onClick={handleSubmit}
          >
            {submitting ? "Submitting…" : "Run LLM anyway"}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
