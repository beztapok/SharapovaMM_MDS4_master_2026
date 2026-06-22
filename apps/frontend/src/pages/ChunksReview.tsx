import {
  ArrowLeft,
  Edit3,
  FileJson,
  ListTree,
  Loader2,
  RotateCw,
  ShieldCheck,
  Sparkles,
  Table as TableIcon,
} from "lucide-react";
import { Fragment, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  useBulkValidateChunks,
  useChunks,
  useRechunk,
  useTriggerChunking,
} from "@/api/chunks";
import { usePushToChroma } from "@/api/ingest";
import { useDocument } from "@/api/documents";
import { useLLMCuratorStatus } from "@/api/llm-curator";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Badge } from "@/components/ui/badge";
import { StatusPill } from "@/components/ui/status-pill";
import { ValidationStatusBadge } from "@/components/chunk-table/ValidationStatusBadge";
import { MetadataEditor } from "@/components/metadata-editor/MetadataEditor";
import { ValidatePanel } from "@/components/chunk-table/ValidatePanel";
import { StructuredContentView } from "@/components/structured-content/StructuredContentView";
import { StructureEditDialog } from "@/components/structured-content/StructureEditDialog";
import type { Chunk } from "@/types/chunk";

type ContentFilter = "all" | "text" | "table" | "image_caption" | "protocol";
type ValidFilter =
  | "all"
  | "pending"
  | "needs_review"
  | "approved"
  | "rejected"
  | "error";

export function ChunksReviewPage() {
  const { id } = useParams<{ id: string }>();
  const { data: doc } = useDocument(id, { pollMs: 5000 });
  const { data, isLoading } = useChunks(id, { pollMs: 5000 });
  // Phase 5 Sprint 4.5 — surface LLM curator status as a chunks-review
  // banner so curator knows whether chunks include LLM-suggested merges
  // and metadata. Disabled / not-run docs render nothing.
  const { data: llmStatus } = useLLMCuratorStatus(id, { pollMs: 5000 });
  const triggerChunk = useTriggerChunking(id ?? "");
  const rechunk = useRechunk(id ?? "");
  const bulkValidate = useBulkValidateChunks(id ?? "");
  const pushToChroma = usePushToChroma(id ?? "");

  const [contentFilter, setContentFilter] = useState<ContentFilter>("all");
  const [validFilter, setValidFilter] = useState<ValidFilter>("all");
  const [editing, setEditing] = useState<Chunk | null>(null);
  const [validating, setValidating] = useState<Chunk | null>(null);
  const [editingStructure, setEditingStructure] = useState<Chunk | null>(null);
  const [expandedMaster, setExpandedMaster] = useState<string | null>(null);
  const [confirmRechunk, setConfirmRechunk] = useState(false);
  const [confirmBulkValidate, setConfirmBulkValidate] = useState(false);
  const [bulkResult, setBulkResult] = useState<string | null>(null);

  const chunks = useMemo<Chunk[]>(() => {
    let list = data?.chunks ?? [];
    if (contentFilter !== "all")
      list = list.filter((c) => c.content_type === contentFilter);
    if (validFilter !== "all")
      list = list.filter((c) => c.validation_status === validFilter);
    return list;
  }, [data, contentFilter, validFilter]);

  const counts = useMemo(() => {
    const out = {
      total: data?.total ?? 0,
      approved: 0,
      pending: 0,
      needs_review: 0,
      rejected: 0,
      error: 0,
      tables: 0,
    };
    for (const c of data?.chunks ?? []) {
      out[c.validation_status as keyof typeof out] =
        ((out[c.validation_status as keyof typeof out] as number) ?? 0) + 1;
      if (c.content_type === "table") out.tables += 1;
    }
    return out;
  }, [data]);

  const noChunksYet = !isLoading && (data?.total ?? 0) === 0;
  const canTrigger = doc && doc.status === "parse_approved";
  // Re-chunk is for the "already chunked" case — same operation can be
  // triggered repeatedly when chunker code changes (e.g. footnote unfold)
  // or element overrides change after first chunking.
  const RE_CHUNK_FROM = new Set([
    "chunked",
    "validated",
    "pushed",
    "failed",
  ]);
  const canRechunk = doc && RE_CHUNK_FROM.has(doc.status);

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <Link
          to={`/documents/${id}`}
          className="inline-flex items-center gap-1 text-sm text-slate-600 hover:text-slate-900"
        >
          <ArrowLeft className="h-4 w-4" /> Back to document
        </Link>
        {doc && (
          <div className="flex items-center gap-2 text-sm text-slate-600">
            <span className="font-medium text-slate-900">{doc.title}</span>
            <span>·</span>
            <span>{doc.language.toUpperCase()}</span>
            <StatusPill status={doc.status} />
          </div>
        )}
      </div>

      <LLMCuratorBanner llmStatus={llmStatus} />

      <div className="flex items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Chunks Review</h1>
          <p className="text-sm text-slate-500">
            Edit metadata, validate dosages. Only{" "}
            <span className="font-medium text-emerald-700">approved</span> chunks reach ChromaDB.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {noChunksYet && (
            <Button
              disabled={!canTrigger || triggerChunk.isPending}
              onClick={() => triggerChunk.mutate()}
            >
              {triggerChunk.isPending ? "Chunking…" : "Run chunking"}
            </Button>
          )}
          {!noChunksYet && (
            <Button
              variant="outline"
              disabled={bulkValidate.isPending || counts.total === 0}
              onClick={() => {
                setBulkResult(null);
                setConfirmBulkValidate(true);
              }}
              title="Approve every chunk at once — intended for testing/demo only"
            >
              {bulkValidate.isPending ? (
                <>
                  <Loader2 className="mr-1 h-4 w-4 animate-spin" />
                  Validating…
                </>
              ) : (
                <>
                  <ShieldCheck className="mr-1 h-4 w-4" />
                  Validate all
                </>
              )}
            </Button>
          )}
          {!noChunksYet && canRechunk && (
            <Button
              variant="outline"
              disabled={rechunk.isPending}
              onClick={() => setConfirmRechunk(true)}
              title="Wipe chunks + validations and regenerate from current parsed.json"
            >
              {rechunk.isPending ? (
                <>
                  <Loader2 className="mr-1 h-4 w-4 animate-spin" />
                  Re-chunking…
                </>
              ) : (
                <>
                  <RotateCw className="mr-1 h-4 w-4" />
                  Re-run chunking
                </>
              )}
            </Button>
          )}
        </div>
      </div>

      {!noChunksYet && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-6">
          <Tile label="Total" value={counts.total} />
          <Tile label="Tables" value={counts.tables} />
          <Tile label="Approved" value={counts.approved} tone="ok" />
          <Tile label="Pending" value={counts.pending} />
          <Tile label="Needs review" value={counts.needs_review} tone="warning" />
          <Tile label="Rejected/error" value={counts.rejected + counts.error} tone="error" />
        </div>
      )}

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <ListTree className="h-4 w-4" />
            Chunks
          </CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {isLoading && (
            <div className="px-6 py-12 text-center text-slate-500">
              <Loader2 className="mx-auto mb-2 h-5 w-5 animate-spin" />
              Loading…
            </div>
          )}

          {noChunksYet && (
            <div className="space-y-2 px-6 py-12 text-center">
              <div className="text-slate-700">No chunks yet.</div>
              <p className="text-xs text-slate-500">
                {canTrigger
                  ? "Click Run chunking above to slice the parsed document."
                  : "Document must reach status parse_approved before chunking is unlocked."}
              </p>
            </div>
          )}

          {!noChunksYet && !isLoading && (
            <div>
              <div className="flex flex-wrap items-center gap-3 border-b border-slate-100 px-6 py-3 text-xs">
                <span className="text-slate-500">Filter:</span>
                <select
                  value={contentFilter}
                  onChange={(e) => setContentFilter(e.target.value as ContentFilter)}
                  className="h-7 rounded border border-slate-300 bg-white px-2 text-xs"
                >
                  <option value="all">all types</option>
                  <option value="text">text</option>
                  <option value="table">table</option>
                  <option value="image_caption">image_caption</option>
                  <option value="protocol">protocol</option>
                </select>
                <select
                  value={validFilter}
                  onChange={(e) => setValidFilter(e.target.value as ValidFilter)}
                  className="h-7 rounded border border-slate-300 bg-white px-2 text-xs"
                >
                  <option value="all">all statuses</option>
                  <option value="pending">pending</option>
                  <option value="needs_review">needs_review</option>
                  <option value="approved">approved</option>
                  <option value="rejected">rejected</option>
                  <option value="error">error</option>
                </select>
                <span className="ml-auto text-slate-500">
                  Showing {chunks.length} of {counts.total}
                </span>
              </div>

              <div className="max-h-[700px] overflow-auto">
                <table className="w-full text-sm">
                  <thead className="sticky top-0 bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
                    <tr>
                      <th className="px-4 py-2 w-10">#</th>
                      <th className="px-4 py-2 w-20">Type</th>
                      <th className="px-4 py-2 w-16">Page</th>
                      <th className="px-4 py-2">Text</th>
                      <th className="px-4 py-2 w-44">Section</th>
                      <th className="px-4 py-2 w-32">Validation</th>
                      <th className="px-4 py-2 w-28 text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {chunks.map((c) => (
                      <Fragment key={c.id}>
                      <tr className="align-top hover:bg-slate-50">
                        <td className="px-4 py-2 font-mono text-xs text-slate-500">
                          {c.index}
                        </td>
                        <td className="px-4 py-2">
                          {c.metadata?.structured_content_kind ? (
                            <div className="space-y-1">
                              <Badge variant="info" className="gap-1">
                                {c.metadata.structured_content_kind}
                              </Badge>
                              <Badge
                                variant={
                                  c.metadata.structured_content_role === "master"
                                    ? "warning"
                                    : "neutral"
                                }
                                className="text-[10px]"
                              >
                                {c.metadata.structured_content_role}
                                {c.metadata.structured_content_index != null &&
                                  ` #${c.metadata.structured_content_index}`}
                              </Badge>
                            </div>
                          ) : c.content_type === "table" ? (
                            <Badge variant="info" className="gap-1">
                              <TableIcon className="h-3 w-3" />
                              table
                            </Badge>
                          ) : (
                            <Badge variant="neutral">{c.content_type}</Badge>
                          )}
                        </td>
                        <td className="px-4 py-2 text-slate-700">
                          {c.page_start === c.page_end
                            ? c.page_start
                            : `${c.page_start}–${c.page_end}`}
                        </td>
                        <td className="px-4 py-2">
                          <div className="max-w-2xl whitespace-pre-wrap break-words text-slate-800">
                            {c.text || (
                              <span className="italic text-slate-400">(empty)</span>
                            )}
                          </div>
                          <div className="mt-1 text-[10px] font-mono text-slate-400">
                            sha256: {c.source_hash.slice(0, 16)}…
                          </div>
                        </td>
                        <td className="px-4 py-2 text-xs text-slate-600">
                          {c.heading_path.length > 0
                            ? c.heading_path.join(" › ")
                            : <span className="italic text-slate-400">—</span>}
                        </td>
                        <td className="px-4 py-2">
                          <ValidationStatusBadge status={c.validation_status} />
                          {c.metadata && c.metadata.species.length > 0 && (
                            <div className="mt-1 flex flex-wrap gap-1">
                              {c.metadata.species.map((s) => (
                                <span
                                  key={s}
                                  className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] text-emerald-700"
                                >
                                  {s}
                                </span>
                              ))}
                            </div>
                          )}
                        </td>
                        <td className="px-4 py-2 text-right">
                          <div className="inline-flex gap-1">
                            {c.metadata?.structured_content_role === "master" && (
                              <Button
                                variant="ghost"
                                size="icon"
                                onClick={() =>
                                  setExpandedMaster(
                                    expandedMaster === c.id ? null : c.id,
                                  )
                                }
                                title={
                                  expandedMaster === c.id
                                    ? "Hide structure"
                                    : "View structure"
                                }
                                aria-label={`Toggle structure view for chunk #${c.index}`}
                              >
                                <ListTree
                                  className={
                                    "h-4 w-4 " +
                                    (expandedMaster === c.id
                                      ? "text-indigo-600"
                                      : "text-slate-500")
                                  }
                                />
                              </Button>
                            )}
                            {c.metadata?.structured_content_role === "master" && (
                              <Button
                                variant="ghost"
                                size="icon"
                                onClick={() => setEditingStructure(c)}
                                title="Edit structure (JSON)"
                                aria-label={`Edit structure for chunk #${c.index}`}
                              >
                                <FileJson className="h-4 w-4 text-slate-500" />
                              </Button>
                            )}
                            <Button
                              variant="ghost"
                              size="icon"
                              onClick={() => setEditing(c)}
                              title="Edit metadata"
                              aria-label={`Edit metadata for chunk #${c.index}`}
                            >
                              <Edit3 className="h-4 w-4 text-slate-500" />
                            </Button>
                            <Button
                              variant="ghost"
                              size="icon"
                              onClick={() => setValidating(c)}
                              title="Validate"
                              aria-label={`Validate chunk #${c.index}`}
                            >
                              <ShieldCheck className="h-4 w-4 text-slate-500" />
                            </Button>
                          </div>
                        </td>
                      </tr>
                      {expandedMaster === c.id &&
                        c.metadata?.structured_content_kind &&
                        c.metadata?.structure && (
                          <tr className="bg-indigo-50/30">
                            <td colSpan={7} className="px-4 py-3">
                              <StructuredContentView
                                kind={c.metadata.structured_content_kind}
                                data={
                                  c.metadata.structure as Record<string, unknown>
                                }
                              />
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      {!noChunksYet && counts.approved > 0 && (
        <Card className="border-emerald-200 bg-emerald-50">
          <CardContent className="flex items-center gap-3 text-sm text-emerald-800">
            <Sparkles className="h-5 w-5" />
            <div className="flex-1">
              {counts.approved} chunk(s) approved and ready to push to ChromaDB.
              Other statuses are filtered out by the embedding worker (Refusal precondition).
            </div>
            <Link
              to={`/documents/${id}/push`}
              className="rounded-md bg-emerald-700 px-3 py-1.5 text-sm font-medium text-white hover:bg-emerald-800"
            >
              Go to Push
            </Link>
          </CardContent>
        </Card>
      )}

      <Dialog
        open={Boolean(editing)}
        onClose={() => setEditing(null)}
        title="Edit chunk metadata"
        description={editing ? `Chunk #${editing.index} · page ${editing.page_start}` : undefined}
        size="xl"
      >
        {editing && id && (
          <MetadataEditor
            chunk={editing}
            documentId={id}
            onSaved={() => setEditing(null)}
          />
        )}
      </Dialog>

      <Dialog
        open={Boolean(validating)}
        onClose={() => setValidating(null)}
        title="Validate chunk"
        description={
          validating ? `Chunk #${validating.index} · page ${validating.page_start}` : undefined
        }
        size="lg"
      >
        {validating && id && (
          <ValidatePanel
            chunk={validating}
            documentId={id}
            onSaved={() => setValidating(null)}
          />
        )}
      </Dialog>

      <StructureEditDialog
        chunk={editingStructure}
        documentId={id}
        onClose={() => setEditingStructure(null)}
      />

      <Dialog
        open={confirmBulkValidate}
        onClose={() => {
          if (!bulkValidate.isPending) setConfirmBulkValidate(false);
        }}
        title="Validate all chunks?"
        description="Approve every chunk of this document in one batch. Intended for testing or demo runs — not for production curation."
        size="md"
      >
        <div className="space-y-3 text-sm">
          <p>
            This will record a single <code>approved</code> validation against{" "}
            <span className="font-medium">{counts.total}</span> chunk
            {counts.total === 1 ? "" : "s"} with{" "}
            <code>kind=general</code> and{" "}
            <code>validated_by=batch-curator</code>.
          </p>
          <ul className="list-disc space-y-1 pl-5 text-slate-600">
            <li>
              Already-final chunks (<code>rejected</code> / <code>error</code>)
              are skipped — their verdict is preserved.
            </li>
            <li>
              All other chunks (pending / needs_review / approved) will end up
              with status <span className="text-emerald-700">approved</span>.
            </li>
            <li>
              Approved chunks are picked up by the embedding worker and pushed
              to ChromaDB automatically.
            </li>
          </ul>
          <p className="rounded border border-amber-300 bg-amber-50 px-3 py-2 text-amber-900">
            Skipping per-chunk review hides metadata errors and dose mistakes.
            Use a real per-chunk validation workflow for production data.
          </p>
          {bulkResult && (
            <div className="rounded border border-emerald-300 bg-emerald-50 px-3 py-2 text-emerald-900">
              {bulkResult}
            </div>
          )}
          {bulkValidate.isError && (
            <div className="rounded border border-red-300 bg-red-50 px-3 py-2 text-red-900">
              {(bulkValidate.error as Error).message}
            </div>
          )}
          <div className="flex flex-wrap justify-end gap-2 pt-2">
            <Button
              variant="outline"
              onClick={() => setConfirmBulkValidate(false)}
              disabled={bulkValidate.isPending || pushToChroma.isPending}
            >
              Cancel
            </Button>
            <Button
              variant="outline"
              disabled={bulkValidate.isPending || pushToChroma.isPending}
              onClick={() =>
                bulkValidate.mutate(
                  {
                    kind: "general",
                    status: "approved",
                    note: "Batch validate-all (testing)",
                    validated_by: "batch-curator",
                  },
                  {
                    onSuccess: (r) => {
                      setBulkResult(
                        `Approved ${r.processed} of ${r.total} chunks` +
                          (r.skipped_final > 0
                            ? ` (${r.skipped_final} preserved as rejected/error)`
                            : "") +
                          ". Click 'Push to ChromaDB' on the document page to send to Chroma.",
                      );
                    },
                  },
                )
              }
            >
              {bulkValidate.isPending && !pushToChroma.isPending ? (
                <>
                  <Loader2 className="mr-1 h-4 w-4 animate-spin" />
                  Validating…
                </>
              ) : (
                <>
                  <ShieldCheck className="mr-1 h-4 w-4" />
                  Approve all only
                </>
              )}
            </Button>
            <Button
              disabled={bulkValidate.isPending || pushToChroma.isPending}
              onClick={async () => {
                try {
                  const r = await bulkValidate.mutateAsync({
                    kind: "general",
                    status: "approved",
                    note: "Batch validate-all + push (testing)",
                    validated_by: "batch-curator",
                  });
                  setBulkResult(
                    `Approved ${r.processed} of ${r.total} chunks. Pushing to ChromaDB…`,
                  );
                  await pushToChroma.mutateAsync();
                  setBulkResult(
                    `Approved ${r.processed} of ${r.total} chunks and queued push to ChromaDB. Track progress on the Push page.`,
                  );
                } catch (e) {
                  // mutation hook surfaces the error via isError; nothing extra here.
                }
              }}
            >
              {bulkValidate.isPending || pushToChroma.isPending ? (
                <>
                  <Loader2 className="mr-1 h-4 w-4 animate-spin" />
                  {pushToChroma.isPending ? "Pushing…" : "Validating…"}
                </>
              ) : (
                <>
                  <ShieldCheck className="mr-1 h-4 w-4" />
                  Approve all + Push to Chroma
                </>
              )}
            </Button>
          </div>
        </div>
      </Dialog>

      <Dialog
        open={confirmRechunk}
        onClose={() => setConfirmRechunk(false)}
        title="Re-run chunking?"
        description="This wipes existing chunks and any validations attached to them."
        size="md"
      >
        <div className="space-y-3 text-sm">
          <p>
            All <span className="font-medium">{counts.total}</span> current
            chunks (including{" "}
            <span className="font-medium text-emerald-700">
              {counts.approved} approved
            </span>
            ) will be deleted and regenerated from the latest{" "}
            <code>parsed.json</code> snapshot.
          </p>
          {doc?.status === "pushed" && (
            <p className="rounded border border-amber-300 bg-amber-50 px-3 py-2 text-amber-900">
              ChromaDB still holds the old chunks under their previous IDs. After
              re-chunking finishes, run <span className="font-medium">Push to
              Chroma</span> again so the index matches Postgres.
            </p>
          )}
          <p className="text-slate-500">
            Use this after a chunker code change (e.g. table footnote
            unfold) or after editing element overrides in Parse Review.
          </p>
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="outline" onClick={() => setConfirmRechunk(false)}>
              Cancel
            </Button>
            <Button
              disabled={rechunk.isPending}
              onClick={() =>
                rechunk.mutate(undefined, {
                  onSuccess: () => setConfirmRechunk(false),
                })
              }
            >
              {rechunk.isPending ? (
                <>
                  <Loader2 className="mr-1 h-4 w-4 animate-spin" />
                  Re-chunking…
                </>
              ) : (
                "Re-run chunking"
              )}
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}

/**
 * Phase 5 Sprint 4.5 — chunks-review banner summarising LLM curator
 * activity on this document. Curator's mental model: «LLM auto-applied
 * merges / groups during chunking + extracted metadata — review for
 * medical accuracy, override if wrong».
 *
 * Three render states based on LLM status:
 *   * null / not_started / skipped → renders nothing (no LLM ran).
 *   * running / queued → blue progress banner.
 *   * complete (all 4 passes) → green «LLM curator applied» banner.
 */
function LLMCuratorBanner({
  llmStatus,
}: {
  llmStatus: { status: string; passes_completed: string[] } | null | undefined;
}) {
  if (!llmStatus) return null;
  if (
    llmStatus.status === "not_started" ||
    llmStatus.status === "skipped"
  ) {
    return null;
  }

  const passes = llmStatus.passes_completed;
  const includesMetadata = passes.includes("metadata");
  const includesStructural = passes.some((p) =>
    ["role", "group", "merge"].includes(p),
  );

  if (llmStatus.status === "running" || llmStatus.status === "queued") {
    return (
      <Card className="border-blue-200 bg-blue-50">
        <CardContent className="flex items-center gap-3 py-3 text-sm">
          <Sparkles className="h-4 w-4 text-blue-600" />
          <span className="text-blue-900">
            <strong>LLM curator analyzing…</strong> Chunks may update as
            metadata extraction completes ({passes.length}/4 passes done).
          </span>
        </CardContent>
      </Card>
    );
  }

  // Terminal — complete or failed.
  const isComplete = passes.length === 4;
  return (
    <Card
      className={
        isComplete
          ? "border-emerald-200 bg-emerald-50"
          : "border-amber-200 bg-amber-50"
      }
    >
      <CardContent className="flex flex-wrap items-center gap-3 py-3 text-sm">
        <Sparkles
          className={
            "h-4 w-4 " +
            (isComplete ? "text-emerald-600" : "text-amber-600")
          }
        />
        <span
          className={
            isComplete ? "text-emerald-900" : "text-amber-900"
          }
        >
          <strong>LLM curator {isComplete ? "complete" : "partial"}:</strong>{" "}
          {includesStructural && (
            <>chunks include LLM-suggested merges + groups</>
          )}
          {includesStructural && includesMetadata && <> ; </>}
          {includesMetadata && (
            <>metadata pre-filled (species / drugs / dosages)</>
          )}
          . Review for medical accuracy; override via Edit if wrong.
        </span>
      </CardContent>
    </Card>
  );
}

function Tile({
  label,
  value,
  tone = "neutral",
}: {
  label: string;
  value: number;
  tone?: "neutral" | "ok" | "warning" | "error";
}) {
  const cls = {
    neutral: "border-slate-200",
    ok: "border-emerald-200 bg-emerald-50",
    warning: "border-amber-200 bg-amber-50",
    error: value > 0 ? "border-red-200 bg-red-50" : "border-slate-200",
  }[tone];
  return (
    <div className={`rounded-md border p-3 ${cls}`}>
      <div className="text-xs uppercase tracking-wide text-slate-500">{label}</div>
      <div className="mt-1 text-2xl font-semibold text-slate-900">{value}</div>
    </div>
  );
}
