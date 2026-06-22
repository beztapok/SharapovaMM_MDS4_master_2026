import {
  ArrowLeft,
  CheckCircle2,
  CircleDashed,
  Loader2,
  Upload,
  XCircle,
} from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useChunks } from "@/api/chunks";
import { useDocument } from "@/api/documents";
import { useIngestionRuns, usePushToChroma } from "@/api/ingest";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { StatusPill } from "@/components/ui/status-pill";
import { formatDate } from "@/lib/utils";

export function PushPage() {
  const { id } = useParams<{ id: string }>();
  const { data: doc } = useDocument(id, { pollMs: 3000 });
  const { data: chunks } = useChunks(id);
  const { data: runs } = useIngestionRuns(id, { pollMs: 3000 });
  const push = usePushToChroma(id ?? "");
  const [conflict, setConflict] = useState<string | null>(null);

  const approvedCount =
    chunks?.chunks.filter((c) => c.validation_status === "approved").length ?? 0;
  const total = chunks?.total ?? 0;
  const skipped = total - approvedCount;

  const onPush = async () => {
    setConflict(null);
    try {
      await push.mutateAsync();
    } catch (e: any) {
      const detail = e?.response?.data?.detail ?? e?.message ?? "Push failed";
      setConflict(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
  };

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

      <h1 className="text-2xl font-semibold">Push to ChromaDB</h1>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Upload className="h-4 w-4" /> Refusal Mechanism summary
          </CardTitle>
          <CardDescription>
            Only chunks with <span className="font-mono">validation_status="approved"</span> get
            embedded and pushed. The rest are skipped — never silently embedded.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid grid-cols-3 gap-3">
            <Tile label="Total chunks" value={total} tone="neutral" />
            <Tile label="Approved (will push)" value={approvedCount} tone="ok" />
            <Tile label="Skipped" value={skipped} tone="warning" />
          </div>

          <div className="flex items-center justify-end gap-2">
            <Button onClick={onPush} disabled={push.isPending || approvedCount === 0}>
              {push.isPending ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" /> Queuing…
                </>
              ) : (
                <>
                  <Upload className="h-4 w-4" />
                  Push {approvedCount} chunk{approvedCount === 1 ? "" : "s"} to Chroma
                </>
              )}
            </Button>
          </div>

          {conflict && (
            <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
              {conflict}
            </div>
          )}
          {push.isSuccess && !conflict && (
            <div className="rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-700">
              Push enqueued — task id <span className="font-mono">{push.data.task_id}</span>.
              Watch the runs table below.
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Ingestion runs</CardTitle>
          <CardDescription>Most recent first.</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {!runs || runs.length === 0 ? (
            <div className="px-6 py-12 text-center text-slate-500">
              No ingestion runs yet for this document.
            </div>
          ) : (
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="px-6 py-3">Status</th>
                  <th className="px-6 py-3">Collection</th>
                  <th className="px-6 py-3">Pushed / Skipped</th>
                  <th className="px-6 py-3">Started</th>
                  <th className="px-6 py-3">Finished</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {runs.map((r) => (
                  <tr key={r.id} className="hover:bg-slate-50">
                    <td className="px-6 py-3">
                      <RunStatus status={r.status} />
                    </td>
                    <td className="px-6 py-3 font-mono text-xs text-slate-700">
                      {r.chroma_collection}
                    </td>
                    <td className="px-6 py-3">
                      <span className="font-medium text-emerald-700">
                        {r.chunks_pushed}
                      </span>
                      <span className="text-slate-400"> / </span>
                      <span className="text-slate-600">{r.chunks_skipped}</span>
                    </td>
                    <td className="px-6 py-3 text-slate-600">
                      {formatDate(r.started_at)}
                    </td>
                    <td className="px-6 py-3 text-slate-600">
                      {r.finished_at ? formatDate(r.finished_at) : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function RunStatus({ status }: { status: string }) {
  const map: Record<string, { Icon: typeof CheckCircle2; cls: string; label: string }> = {
    done: { Icon: CheckCircle2, cls: "text-emerald-700", label: "done" },
    running: { Icon: Loader2, cls: "text-blue-600 animate-spin", label: "running" },
    failed: { Icon: XCircle, cls: "text-red-600", label: "failed" },
  };
  const cfg = map[status] ?? { Icon: CircleDashed, cls: "text-slate-500", label: status };
  const Icon = cfg.Icon;
  return (
    <span className={`inline-flex items-center gap-1 text-sm ${cfg.cls}`}>
      <Icon className="h-4 w-4" />
      {cfg.label}
    </span>
  );
}

function Tile({
  label,
  value,
  tone,
}: {
  label: string;
  value: number;
  tone: "neutral" | "ok" | "warning";
}) {
  const cls = {
    neutral: "border-slate-200",
    ok: value > 0 ? "border-emerald-200 bg-emerald-50" : "border-slate-200",
    warning: value > 0 ? "border-amber-200 bg-amber-50" : "border-slate-200",
  }[tone];
  return (
    <div className={`rounded-md border p-4 ${cls}`}>
      <div className="text-xs uppercase tracking-wide text-slate-500">{label}</div>
      <div className="mt-1 text-3xl font-semibold text-slate-900">{value}</div>
    </div>
  );
}
