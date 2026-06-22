/**
 * Phase 4 Sprint 4 — bilateral resolution form.
 *
 * Two dropdowns (existing_action + incoming_action) × note textarea ×
 * 3 action buttons (Apply, Defer, Dismiss).
 *
 * Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-8 Detail view.
 */

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  useDeferConflict,
  useDismissConflict,
  useResolveConflict,
  type ConflictAction,
  type ConflictDetail,
} from "@/api/conflicts";

const ACTION_LABELS: Record<ConflictAction, string> = {
  current: "Keep as current",
  archive: "Move to archive",
};

const ACTIONS: ConflictAction[] = ["current", "archive"];

export function BilateralResolutionForm({ conflict }: { conflict: ConflictDetail }) {
  // Override mode? When auto_resolved, default to mirror the stored resolution
  // so the curator can flip it; when pending, default to the auto-resolver
  // hint pattern (incoming=current, existing=archive — newer-supersedes).
  const initialExisting: ConflictAction =
    conflict.resolution?.existing_action ?? "current";
  const initialIncoming: ConflictAction =
    conflict.resolution?.incoming_action ?? "current";

  const [existingAction, setExistingAction] = useState<ConflictAction>(initialExisting);
  const [incomingAction, setIncomingAction] = useState<ConflictAction>(initialIncoming);
  const [note, setNote] = useState<string>(conflict.note ?? "");
  const [serverError, setServerError] = useState<string | null>(null);
  const [dismissNote, setDismissNote] = useState<string>("");

  const resolve = useResolveConflict(conflict.id);
  const defer = useDeferConflict(conflict.id);
  const dismiss = useDismissConflict(conflict.id);

  const isTerminal = conflict.status === "resolved" || conflict.status === "dismissed";
  const isAutoResolved = conflict.status === "auto_resolved";

  const anyPending = resolve.isPending || defer.isPending || dismiss.isPending;

  function handleResolve() {
    setServerError(null);
    resolve.mutate(
      {
        existing_action: existingAction,
        incoming_action: incomingAction,
        note: note.trim() || null,
      },
      {
        onError: (err) => setServerError((err as Error).message),
      },
    );
  }

  function handleDefer() {
    setServerError(null);
    defer.mutate(
      { note: note.trim() || null },
      { onError: (err) => setServerError((err as Error).message) },
    );
  }

  function handleDismiss() {
    setServerError(null);
    if (!dismissNote.trim()) {
      setServerError("Dismiss note is required — explain why this is a false positive.");
      return;
    }
    dismiss.mutate(
      { note: dismissNote.trim() },
      { onError: (err) => setServerError((err as Error).message) },
    );
  }

  if (isTerminal) {
    return (
      <div className="rounded-lg border border-slate-200 bg-slate-50 p-4 text-sm">
        <p className="font-medium text-slate-700" data-testid="conflict-terminal-banner">
          This conflict is{" "}
          <span className="lowercase">{conflict.status}</span>.
        </p>
        {conflict.resolution && (
          <p className="mt-1 text-xs text-slate-500">
            Existing → {ACTION_LABELS[conflict.resolution.existing_action]}; Incoming →{" "}
            {ACTION_LABELS[conflict.resolution.incoming_action]}
          </p>
        )}
        {conflict.note && (
          <p className="mt-2 italic text-slate-600">“{conflict.note}”</p>
        )}
        {conflict.resolved_at && (
          <p className="mt-1 text-xs text-slate-500">
            by {conflict.resolved_by ?? "unknown"} at {conflict.resolved_at}
          </p>
        )}
      </div>
    );
  }

  return (
    <form
      className="space-y-4 rounded-lg border border-slate-200 bg-white p-4"
      onSubmit={(e) => {
        e.preventDefault();
        handleResolve();
      }}
      data-testid="bilateral-resolution-form"
    >
      {isAutoResolved && (
        <div
          className="rounded bg-blue-50 px-3 py-2 text-sm text-blue-800"
          data-testid="auto-resolved-banner"
        >
          Auto-resolved by recency + authority. You can override below.
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <ActionField
          testId="existing-action-select"
          label="Existing (current) →"
          value={existingAction}
          onChange={setExistingAction}
        />
        <ActionField
          testId="incoming-action-select"
          label="Incoming (new) →"
          value={incomingAction}
          onChange={setIncomingAction}
        />
      </div>

      <label className="block space-y-1 text-sm">
        <span className="font-medium text-slate-700">Curator note (optional)</span>
        <Textarea
          rows={2}
          maxLength={1000}
          placeholder="Why this decision?"
          value={note}
          onChange={(e) => setNote(e.target.value)}
          data-testid="resolve-note"
        />
      </label>

      {serverError && (
        <p className="text-sm text-red-600" data-testid="resolve-error">
          {serverError}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={anyPending} data-testid="apply-decision">
          {resolve.isPending ? "Applying…" : isAutoResolved ? "Override decision" : "Apply decision"}
        </Button>
        <Button
          type="button"
          variant="outline"
          disabled={anyPending}
          onClick={handleDefer}
          data-testid="defer-conflict"
        >
          {defer.isPending ? "Deferring…" : "Defer"}
        </Button>
      </div>

      <details className="rounded border border-slate-200 bg-slate-50 p-3" data-testid="dismiss-details">
        <summary className="cursor-pointer text-sm font-medium text-slate-700">
          Dismiss as false positive
        </summary>
        <div className="mt-3 space-y-2">
          <Textarea
            rows={2}
            maxLength={1000}
            placeholder="Required — explain why this isn't a real conflict (e.g. 'taxonomy issue — alias missing')"
            value={dismissNote}
            onChange={(e) => setDismissNote(e.target.value)}
            data-testid="dismiss-note"
          />
          <Button
            type="button"
            variant="danger"
            disabled={anyPending}
            onClick={handleDismiss}
            data-testid="dismiss-confirm"
          >
            {dismiss.isPending ? "Dismissing…" : "Confirm dismiss"}
          </Button>
        </div>
      </details>
    </form>
  );
}

function ActionField({
  label,
  value,
  onChange,
  testId,
}: {
  label: string;
  value: ConflictAction;
  onChange: (v: ConflictAction) => void;
  testId?: string;
}) {
  return (
    <label className="block space-y-1 text-sm">
      <span className="font-medium text-slate-700">{label}</span>
      <select
        className="h-9 w-full rounded-md border border-slate-300 bg-white px-3 text-sm focus:border-slate-500 focus:outline-none focus:ring-2 focus:ring-slate-200"
        value={value}
        onChange={(e) => onChange(e.target.value as ConflictAction)}
        data-testid={testId}
      >
        {ACTIONS.map((a) => (
          <option key={a} value={a}>
            {ACTION_LABELS[a]}
          </option>
        ))}
      </select>
    </label>
  );
}
