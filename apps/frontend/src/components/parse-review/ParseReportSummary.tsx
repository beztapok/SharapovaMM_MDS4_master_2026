import { CheckCircle2, Loader2, Lock, ShieldCheck, ShieldX } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { useApproveParsing, useParseReport } from "@/api/parse-review";
import { useTriggerChunking } from "@/api/chunks";

interface ParseReportSummaryProps {
  documentId: string;
  onJumpToPage: (n: number) => void;
}

const STATUS_CLASS: Record<string, string> = {
  ok: "bg-emerald-100 text-emerald-700",
  warning: "bg-amber-100 text-amber-700",
  error: "bg-red-100 text-red-700",
  info: "bg-slate-100 text-slate-700",
};

export function ParseReportSummary({
  documentId,
  onJumpToPage,
}: ParseReportSummaryProps) {
  const { data: report, isLoading, error } = useParseReport(documentId);
  const approve = useApproveParsing(documentId);
  const triggerChunk = useTriggerChunking(documentId);
  const navigate = useNavigate();
  const [conflictMsg, setConflictMsg] = useState<string | null>(null);
  const [showStartChunking, setShowStartChunking] = useState(false);
  const [chunkErr, setChunkErr] = useState<string | null>(null);

  if (isLoading) return <div className="text-slate-500">Loading report…</div>;
  if (error) return <div className="text-red-600">{(error as Error).message}</div>;
  if (!report) return null;

  const onApprove = async () => {
    setConflictMsg(null);
    const r = await approve.mutateAsync();
    if (!r.ok && r.conflict) {
      const parts: string[] = [r.conflict.detail];
      if (r.conflict.blocking_pages.length)
        parts.push(`Blocking: ${r.conflict.blocking_pages.join(", ")}`);
      if (r.conflict.rejected_pages.length)
        parts.push(`Rejected: ${r.conflict.rejected_pages.join(", ")}`);
      setConflictMsg(parts.join(" · "));
      return;
    }
    // Approve succeeded — offer to start chunking right now. Curator can also
    // dismiss and run it later from the Chunks Review page.
    setShowStartChunking(true);
  };

  const onConfirmStartChunking = async () => {
    setChunkErr(null);
    try {
      await triggerChunk.mutateAsync();
      setShowStartChunking(false);
      navigate(`/documents/${documentId}/chunks-review`);
    } catch (e) {
      setChunkErr((e as Error).message || "Failed to start chunking");
    }
  };

  const canApprove = report.gate.can_approve;
  // Visual hierarchy hint: this is the FINAL step — make the card stand out
  // with a stronger border and a contextual icon so reviewers know it's
  // distinct from the per-page sections above.
  const cardClass = canApprove
    ? "border-2 border-emerald-300 shadow-md"
    : "border-2 border-amber-300 shadow-md";

  return (
    <Card className={cardClass}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg">
          {canApprove ? (
            <CheckCircle2 className="h-5 w-5 text-emerald-600" />
          ) : (
            <Lock className="h-5 w-5 text-amber-600" />
          )}
          Final approval
        </CardTitle>
        <CardDescription>
          <strong>Final step.</strong> Approve the document so the system can
          prepare it for the knowledge base. Auto-checks below cover OCR
          confidence, encoding, table integrity, page count.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {/* Counters */}
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Tile label="Total pages" value={report.total_pages} tone="info" />
          <Tile label="OK" value={report.pages_ok} tone="ok" />
          <Tile label="Warning" value={report.pages_warning} tone="warning" />
          <Tile label="Error" value={report.pages_error} tone="error" />
        </div>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Tile label="Reviewed" value={report.pages_reviewed} tone="info" />
          <Tile label="Approved" value={report.pages_approved} tone="ok" />
          <Tile label="Rejected" value={report.pages_rejected} tone="error" />
          <Tile
            label="Tables"
            value={report.elements_summary.tables ?? 0}
            tone="info"
          />
        </div>

        {/* Auto checks */}
        <div className="rounded-md border border-slate-200 p-3">
          <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">
            Document checks
          </div>
          <ul className="space-y-1.5 text-sm">
            {Object.entries(report.checks).map(([id, check]) => (
              <li key={id} className="flex items-start gap-2">
                <span
                  className={
                    "rounded px-1.5 py-0.5 text-[10px] font-medium uppercase " +
                    (STATUS_CLASS[check.status] ?? "bg-slate-100 text-slate-700")
                  }
                >
                  {check.status}
                </span>
                <div>
                  <div className="font-mono text-xs text-slate-500">{id}</div>
                  <div className="text-slate-800">{check.detail}</div>
                </div>
              </li>
            ))}
          </ul>
        </div>

        {/* Issues jump list */}
        {(report.gate.blocking_pages.length > 0 ||
          report.gate.rejected_pages.length > 0) && (
          <div className="rounded-md border border-amber-200 bg-amber-50 p-3 text-sm">
            <div className="mb-2 font-medium text-amber-800">
              Pages that block approval
            </div>
            <div className="flex flex-wrap gap-2">
              {report.gate.blocking_pages.map((n) => (
                <button
                  key={`b-${n}`}
                  onClick={() => onJumpToPage(n)}
                  className="rounded border border-amber-300 bg-white px-2 py-0.5 text-xs hover:bg-amber-100"
                >
                  p. {n}
                </button>
              ))}
              {report.gate.rejected_pages.map((n) => (
                <button
                  key={`r-${n}`}
                  onClick={() => onJumpToPage(n)}
                  className="rounded border border-red-300 bg-white px-2 py-0.5 text-xs text-red-700 hover:bg-red-100"
                >
                  rejected p. {n}
                </button>
              ))}
            </div>
            {report.gate.reason && (
              <div className="mt-2 text-xs text-amber-700">{report.gate.reason}</div>
            )}
          </div>
        )}

        {/* Approve gate */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 pt-4">
          <div className="text-sm text-slate-600">
            {canApprove ? (
              <span className="inline-flex items-center gap-1 text-emerald-700">
                <ShieldCheck className="h-4 w-4" /> All pages confirmed — ready to approve.
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 text-amber-700">
                <ShieldX className="h-4 w-4" /> Resolve blocking pages first.
              </span>
            )}
          </div>
          <Button
            onClick={onApprove}
            disabled={approve.isPending || !canApprove}
            variant={canApprove ? "primary" : "outline"}
          >
            <CheckCircle2 className="h-4 w-4" />
            {approve.isPending ? "Approving…" : "Approve document"}
          </Button>
        </div>

        {conflictMsg && (
          <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
            {conflictMsg}
          </div>
        )}
      </CardContent>

      <Dialog
        open={showStartChunking}
        onClose={() => setShowStartChunking(false)}
        title="Start chunking?"
        description="The document is approved. Run chunking now to split the content into chunks for metadata review and downstream RAG indexing."
        size="sm"
      >
        <div className="space-y-4">
          <ul className="list-disc space-y-1 pl-5 text-sm text-slate-600">
            <li>
              Chunker will split the parsed content into atomic chunks
              (paragraphs, tables, pictures) and infer metadata.
            </li>
            <li>
              You will be taken to the Chunks Review page where you can edit
              metadata and validate dosages before pushing to ChromaDB.
            </li>
            <li>
              You can also run this later from the Chunks Review page.
            </li>
          </ul>
          {chunkErr && (
            <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
              {chunkErr}
            </div>
          )}
          <div className="flex items-center justify-end gap-2 pt-2">
            <Button
              variant="outline"
              onClick={() => setShowStartChunking(false)}
              disabled={triggerChunk.isPending}
            >
              Not now
            </Button>
            <Button
              variant="primary"
              onClick={onConfirmStartChunking}
              disabled={triggerChunk.isPending}
            >
              {triggerChunk.isPending ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" />
                  Starting…
                </>
              ) : (
                <>
                  <CheckCircle2 className="h-4 w-4" />
                  Start chunking
                </>
              )}
            </Button>
          </div>
        </div>
      </Dialog>
    </Card>
  );
}

function Tile({
  label,
  value,
  tone,
}: {
  label: string;
  value: number;
  tone: "ok" | "warning" | "error" | "info";
}) {
  const cls = {
    ok: "border-emerald-200 bg-emerald-50",
    warning: "border-amber-200 bg-amber-50",
    error: value > 0 ? "border-red-200 bg-red-50" : "border-slate-200",
    info: "border-slate-200",
  }[tone];
  return (
    <div className={`rounded-md border p-3 ${cls}`}>
      <div className="text-xs uppercase tracking-wide text-slate-500">{label}</div>
      <div className="mt-1 text-2xl font-semibold text-slate-900">{value}</div>
    </div>
  );
}
