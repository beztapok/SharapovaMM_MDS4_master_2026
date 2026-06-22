/**
 * Phase 4 Sprint 5 — override suggested_canonical before approving.
 *
 * Two ways the curator interacts with a cluster: (a) accept the
 * suggested canonical as-is, (b) override it. This dialog is the
 * second path — opens with the suggested value pre-filled, curator
 * edits, presses Save → returns the new value to the parent which
 * calls the approve mutation.
 *
 * Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10 step 5.
 */

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";

interface Props {
  open: boolean;
  initial: string;
  onCancel: () => void;
  onSave: (canonical: string) => void;
}

export function EditCanonicalDialog({
  open,
  initial,
  onCancel,
  onSave,
}: Props) {
  const [value, setValue] = useState(initial);
  // Re-seed when the dialog opens on a new cluster.
  if (open && value !== initial && value === "") {
    setValue(initial);
  }

  return (
    <Dialog
      open={open}
      onClose={onCancel}
      title="Override suggested canonical"
      description="Use the curator's preferred canonical form instead of the most-frequent member. All cluster members will be aliased to this value."
      size="md"
    >
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          const trimmed = value.trim();
          if (!trimmed) return;
          onSave(trimmed);
        }}
      >
        <label className="block space-y-1 text-sm">
          <span className="font-medium text-slate-700">Canonical value</span>
          <Input
            data-testid="edit-canonical-input"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            maxLength={256}
            autoFocus
          />
        </label>

        <div className="flex items-center justify-end gap-2">
          <Button
            type="button"
            variant="ghost"
            onClick={onCancel}
            data-testid="edit-canonical-cancel"
          >
            Cancel
          </Button>
          <Button
            type="submit"
            disabled={!value.trim()}
            data-testid="edit-canonical-save"
          >
            Save
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
