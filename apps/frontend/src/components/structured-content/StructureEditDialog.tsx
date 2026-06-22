import { AlertCircle, Loader2, Save, X } from "lucide-react";
import { useEffect, useState } from "react";
import { useUpdateChunkStructure } from "@/api/structured-content";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import type { Chunk, StructuredContentKind } from "@/types/chunk";

interface Props {
  chunk: Chunk | null;
  documentId: string | undefined;
  onClose: () => void;
}

/**
 * Raw-JSON editor for a structured-content master chunk's `structure` field.
 *
 * MVP scope (per phase-1-structured-content plan §1.5):
 *  - Single <textarea> with the formatted JSON.
 *  - Local JSON parse on Save so the curator gets immediate feedback on syntax
 *    errors before the round-trip.
 *  - Server-side strict schema validation surfaces as a 422 with details.
 *
 * Per-kind form-based editors are out of scope here — they'll come later if
 * the JSON editor proves too cumbersome.
 */
export function StructureEditDialog({ chunk, documentId, onClose }: Props) {
  const mutation = useUpdateChunkStructure(documentId);
  const [draft, setDraft] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);

  const masterStructure = chunk?.metadata?.structure ?? null;
  const kind: StructuredContentKind | null =
    (chunk?.metadata?.structured_content_kind as StructuredContentKind | null) ?? null;

  // Reset draft whenever a new chunk is opened.
  useEffect(() => {
    if (chunk && masterStructure) {
      setDraft(JSON.stringify(masterStructure, null, 2));
      setLocalError(null);
      mutation.reset();
    }
  }, [chunk?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const open = !!chunk && !!masterStructure && !!kind;

  const handleSave = () => {
    if (!chunk) return;
    setLocalError(null);
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(draft);
    } catch (e) {
      setLocalError(`JSON parse error: ${(e as Error).message}`);
      return;
    }
    mutation.mutate(
      { chunk_id: chunk.id, structure: parsed },
      { onSuccess: () => onClose() },
    );
  };

  const serverError = mutation.isError
    ? (mutation.error as Error & { response?: { data?: { detail?: unknown } } })
        ?.response?.data?.detail ?? (mutation.error as Error).message
    : null;

  return (
    <Dialog
      open={open}
      onClose={onClose}
      size="xl"
      title={`Edit structure — ${kind ?? ""}`}
      description="Raw JSON editor. Server validates against the kind-specific schema and regenerates all children chunks from the new structure. Kind cannot be changed here — delete and re-extract the picture instead."
    >
      <div className="space-y-2">
        <Textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          rows={20}
          className="font-mono text-xs"
          spellCheck={false}
          data-testid="structure-json-editor"
        />
        {localError && (
          <div className="flex items-start gap-2 rounded border border-red-200 bg-red-50 p-2 text-sm text-red-700">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{localError}</span>
          </div>
        )}
        {serverError && (
          <div className="rounded border border-red-200 bg-red-50 p-2 text-xs text-red-700">
            <div className="mb-1 font-medium">Server validation failed:</div>
            <pre className="overflow-x-auto whitespace-pre-wrap">
              {typeof serverError === "string"
                ? serverError
                : JSON.stringify(serverError, null, 2)}
            </pre>
          </div>
        )}
        <div className="mt-4 flex items-center justify-end gap-2 border-t border-slate-100 pt-3">
          <Button variant="ghost" onClick={onClose} disabled={mutation.isPending}>
            <X className="h-4 w-4" /> Cancel
          </Button>
          <Button variant="primary" onClick={handleSave} disabled={mutation.isPending}>
            {mutation.isPending ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" /> Saving…
              </>
            ) : (
              <>
                <Save className="h-4 w-4" /> Save & regenerate children
              </>
            )}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
