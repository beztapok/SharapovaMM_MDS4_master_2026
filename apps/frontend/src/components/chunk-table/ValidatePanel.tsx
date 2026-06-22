import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { useCreateValidation } from "@/api/chunks";
import type { Chunk, ValidationKind, ValidationStatus } from "@/types/chunk";

interface ValidatePanelProps {
  chunk: Chunk;
  documentId: string;
  onSaved?: () => void;
}

export function ValidatePanel({ chunk, documentId, onSaved }: ValidatePanelProps) {
  const [kind, setKind] = useState<ValidationKind>("general");
  const [status, setStatus] = useState<ValidationStatus>("approved");
  const [note, setNote] = useState("");
  const [validatedBy, setValidatedBy] = useState("reviewer");
  const create = useCreateValidation(documentId);

  const submit = async () => {
    await create.mutateAsync({
      chunk_id: chunk.id,
      payload: { kind, status, note: note.trim() || null, validated_by: validatedBy.trim() || null },
    });
    setNote("");
    onSaved?.();
  };

  return (
    <div className="space-y-3">
      <div className="rounded-md border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600">
        <div className="font-mono text-[11px] text-slate-500">chunk #{chunk.index}</div>
        <div className="mt-1 line-clamp-3">{chunk.text}</div>
      </div>

      <div className="grid grid-cols-2 gap-3">
        <div>
          <label className="mb-1 block text-xs font-medium text-slate-600">Kind</label>
          <select
            value={kind}
            onChange={(e) => setKind(e.target.value as ValidationKind)}
            className="h-9 w-full rounded-md border border-slate-300 bg-white px-2 text-sm"
          >
            <option value="general">general</option>
            <option value="dosage">dosage</option>
            <option value="contraindication">contraindication</option>
          </select>
        </div>
        <div>
          <label className="mb-1 block text-xs font-medium text-slate-600">Status</label>
          <select
            value={status}
            onChange={(e) => setStatus(e.target.value as ValidationStatus)}
            className="h-9 w-full rounded-md border border-slate-300 bg-white px-2 text-sm"
          >
            <option value="approved">approved</option>
            <option value="needs_review">needs_review</option>
            <option value="rejected">rejected</option>
            <option value="error">error</option>
          </select>
        </div>
      </div>

      <div>
        <label className="mb-1 block text-xs font-medium text-slate-600">
          Note (optional but encouraged for non-approved verdicts)
        </label>
        <Textarea
          value={note}
          onChange={(e) => setNote(e.target.value)}
          rows={3}
          placeholder="Brief justification, e.g. 'Dose range matches Plumb's 10th ed.'"
        />
      </div>

      <div>
        <label className="mb-1 block text-xs font-medium text-slate-600">Reviewer</label>
        <input
          value={validatedBy}
          onChange={(e) => setValidatedBy(e.target.value)}
          className="h-9 w-full rounded-md border border-slate-300 bg-white px-3 text-sm"
        />
      </div>

      {create.isError && (
        <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
          {(create.error as Error).message}
        </div>
      )}

      <div className="flex justify-end gap-2">
        <Button variant="outline" onClick={() => onSaved?.()}>
          Cancel
        </Button>
        <Button onClick={submit} disabled={create.isPending}>
          {create.isPending ? "Saving…" : "Record validation"}
        </Button>
      </div>
    </div>
  );
}
