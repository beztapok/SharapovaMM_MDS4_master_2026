import {
  ArrowLeft,
  CheckCircle2,
  ChevronRight,
  FileSearch,
  ListTree,
  Upload,
} from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  CardDescription,
} from "@/components/ui/card";
import { StatusPill } from "@/components/ui/status-pill";
import { useDocument } from "@/api/documents";
import {
  useDismissLLMCurator,
  useLLMCostEstimate,
  useLLMCuratorStatus,
  useRunLLMCuratorNow,
} from "@/api/llm-curator";
import { CostEstimateBadge } from "@/components/documents/CostEstimateBadge";
import { ForceRunModal } from "@/components/documents/ForceRunModal";
import { LifecycleForm } from "@/components/documents/LifecycleForm";
import { ParseProgressBanner } from "@/components/documents/ParseProgressBanner";
import { PdfTypeBadge } from "@/components/documents/PdfTypeBadge";
import { formatDate } from "@/lib/utils";
import { STATUS_ORDER, type ProcessingStatus } from "@/types/document";

export function DocumentDetailPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();

  // Poll while pipeline is in flight; stop polling at terminal states.
  const { data: doc, isLoading, error } = useDocument(id, { pollMs: 3000 });

  if (isLoading) return <div className="text-slate-500">Loading…</div>;
  if (error || !doc) {
    return (
      <div className="space-y-4">
        <Button variant="ghost" size="sm" onClick={() => navigate("/documents")}>
          <ArrowLeft className="h-4 w-4" /> Back
        </Button>
        <div className="text-red-600">
          Document not found: {(error as Error | undefined)?.message ?? "unknown error"}
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-2 text-sm text-slate-500">
        <Link to="/documents" className="hover:text-slate-900">
          Documents
        </Link>
        <ChevronRight className="h-4 w-4" />
        <span className="truncate text-slate-900">{doc.title}</span>
      </div>

      <div className="flex items-start justify-between gap-4">
        <div className="space-y-1">
          <h1 className="text-2xl font-semibold">{doc.title}</h1>
          <p className="text-sm text-slate-500">
            {doc.filename} · {doc.language.toUpperCase()} · uploaded{" "}
            {formatDate(doc.created_at)}
          </p>
          <PdfTypeBadge
            parseOcrUsed={doc.parse_ocr_used}
            detectionReason={doc.parse_ocr_detection_reason}
          />
        </div>
        <StatusPill status={doc.status} />
      </div>

      <ParseProgressBanner documentId={doc.id} documentStatus={doc.status} />

      <LLMCuratorPanel documentId={doc.id} parseDone={
        ["parsed", "parse_reviewing", "parse_approved", "chunking",
         "chunked", "validated", "pushed"].includes(doc.status)
      } />

      <PipelineProgress status={doc.status} />

      {doc.error && (
        <Card className="border-red-200 bg-red-50">
          <CardHeader>
            <CardTitle className="text-red-700">Error</CardTitle>
          </CardHeader>
          <CardContent>
            <pre className="whitespace-pre-wrap font-mono text-sm text-red-700">
              {doc.error}
            </pre>
          </CardContent>
        </Card>
      )}

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <ActionCard
          icon={<FileSearch className="h-5 w-5" />}
          title="Parse Review"
          description="Side-by-side QA of the parsed pages. Approve to unlock chunking."
          to={`/documents/${doc.id}/parse-review`}
          enabled={["parsed", "parse_reviewing", "parse_approved", "chunking", "chunked", "validated", "pushed"].includes(
            doc.status,
          )}
          enabledHint="Available after parsing completes."
        />
        <ActionCard
          icon={<ListTree className="h-5 w-5" />}
          title="Chunks Review"
          description="Inspect chunks, edit metadata, validate dosages."
          to={`/documents/${doc.id}/chunks-review`}
          enabled={["parse_approved", "chunking", "chunked", "validated", "pushed"].includes(doc.status)}
          enabledHint="Locked until you approve parsing — open Parse Review and press “Approve document” in the Final approval card at the bottom."
          hintTo={`/documents/${doc.id}/parse-review`}
          hintCta="Go to Parse Review to approve"
        />
        <ActionCard
          icon={<Upload className="h-5 w-5" />}
          title="Push to ChromaDB"
          description="Send approved chunks to the vector store."
          to={`/documents/${doc.id}/push`}
          enabled={["validated", "pushed"].includes(doc.status)}
          enabledHint="Available after validation completes."
        />
      </div>

      <LifecycleForm doc={doc} />
    </div>
  );
}

function LLMCuratorPanel({
  documentId,
  parseDone,
}: {
  documentId: string;
  parseDone: boolean;
}) {
  const [showForceRun, setShowForceRun] = useState(false);

  // Don't query until parsing has run (page count is needed by the
  // estimator). Avoids a spurious empty-tier badge during parse.
  const { data: estimate, isLoading: estLoading } = useLLMCostEstimate(
    documentId,
    { enabled: parseDone },
  );
  const { data: status } = useLLMCuratorStatus(documentId, {
    enabled: parseDone,
  });
  const dismiss = useDismissLLMCurator(documentId);
  const runNow = useRunLLMCuratorNow(documentId);

  if (!parseDone) return null;

  const isSkipped = status?.status === "skipped";
  const skippedReason = status?.skipped_reason ?? null;
  const isRedTier = estimate?.tier === "red";
  const isAlreadyForceRun = status?.forced_run_at != null;
  const showForceRunButton = isRedTier && !isAlreadyForceRun;

  // Sprint 4.6.3 — manual "Run now" button. Visible when:
  //   (a) LLM curator hasn't started yet (not_started) — covers the
  //       LLM_CURATOR_ENABLED=False env case where parse_pdf finalize
  //       skipped auto-enqueue
  //   (b) Document is `skipped` for user_disabled or bedrock_outage —
  //       curator changed their mind / outage cleared.
  // NOT visible when red tier — that path uses ForceRunModal which
  // requires the confirmation text + carries the $50 ceiling.
  // NOT visible when status is queued / running / complete / failed —
  // there's nothing to run-now in those states.
  const canRunNow =
    !isRedTier
    && estimate != null
    && (
      status?.status === "not_started"
      || (status?.status === "skipped" && skippedReason !== "cost_too_high")
    );

  return (
    <Card>
      <CardHeader className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="text-base">LLM Curator</CardTitle>
          <CostEstimateBadge
            estimate={estimate}
            skippedReason={skippedReason}
            isLoading={estLoading}
          />
        </div>
        <CardDescription>
          AI-assisted parse review. Curator approval still required (INV-9).
        </CardDescription>
      </CardHeader>
      <CardContent>
        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600">
          {status && (
            <span data-testid="llm-status">
              Status: <strong>{status.status}</strong>
              {status.cost_actual_usd != null && (
                <>
                  {" "}· actual ${status.cost_actual_usd.toFixed(2)}
                  {status.cost_estimate_usd != null && (
                    <> / est ${status.cost_estimate_usd.toFixed(2)}</>
                  )}
                </>
              )}
              {status.passes_completed.length > 0 && (
                <> · passes: {status.passes_completed.join(", ")}</>
              )}
            </span>
          )}
          <div className="ml-auto flex flex-wrap items-center gap-2">
            {canRunNow && (
              <Button
                variant="primary"
                size="sm"
                disabled={runNow.isPending}
                onClick={() => {
                  if (
                    window.confirm(
                      estimate
                        ? `Run LLM curator now? Estimated cost: $${estimate.estimate_usd.toFixed(2)} (${estimate.tier} tier).`
                        : "Run LLM curator now?",
                    )
                  ) {
                    runNow.mutate();
                  }
                }}
                data-testid="run-llm-now"
              >
                {runNow.isPending ? "Starting…" : "Run LLM curator"}
              </Button>
            )}
            {showForceRunButton && (
              <Button
                variant="danger"
                size="sm"
                onClick={() => setShowForceRun(true)}
                data-testid="open-force-run"
              >
                Run LLM anyway
              </Button>
            )}
            {!isSkipped && (
              <Button
                variant="ghost"
                size="sm"
                disabled={dismiss.isPending}
                onClick={() => {
                  if (
                    window.confirm(
                      "Disable LLM curator for this document? You can re-trigger with Run LLM curator.",
                    )
                  ) {
                    dismiss.mutate();
                  }
                }}
                data-testid="dismiss-llm"
              >
                Dismiss
              </Button>
            )}
          </div>
        </div>
      </CardContent>
      <ForceRunModal
        documentId={documentId}
        estimate={estimate}
        open={showForceRun}
        onClose={() => setShowForceRun(false)}
      />
    </Card>
  );
}

function ActionCard({
  icon,
  title,
  description,
  to,
  enabled,
  enabledHint,
  hintTo,
  hintCta,
}: {
  icon: React.ReactNode;
  title: string;
  description: string;
  to: string;
  enabled: boolean;
  enabledHint: string;
  /** When the card is locked, an optional link to the step that unlocks it. */
  hintTo?: string;
  hintCta?: string;
}) {
  const body = (
    <Card className={enabled ? "" : "opacity-60"}>
      <CardHeader>
        <div className="flex items-center gap-2 text-slate-700">{icon}</div>
        <CardTitle>{title}</CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent>
        {enabled ? (
          <span className="inline-flex items-center gap-1 text-sm font-medium text-slate-900">
            Open <ChevronRight className="h-4 w-4" />
          </span>
        ) : (
          <div className="space-y-1.5">
            <div className="text-xs text-slate-500">{enabledHint}</div>
            {hintTo && hintCta && (
              <Link
                to={hintTo}
                className="inline-flex items-center gap-1 text-xs font-medium text-indigo-600 hover:text-indigo-800"
              >
                {hintCta} <ChevronRight className="h-3.5 w-3.5" />
              </Link>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
  return enabled ? <Link to={to}>{body}</Link> : body;
}

function PipelineProgress({ status }: { status: ProcessingStatus }) {
  const idx = STATUS_ORDER.indexOf(status);
  const isFailed = status === "failed";
  return (
    <Card>
      <CardContent>
        <ol className="flex flex-wrap items-center gap-x-2 gap-y-2 text-xs">
          {STATUS_ORDER.map((s, i) => {
            const reached = !isFailed && i <= idx;
            const current = !isFailed && i === idx;
            return (
              <li key={s} className="flex items-center gap-2">
                <span
                  className={
                    "flex h-6 w-6 items-center justify-center rounded-full border " +
                    (reached
                      ? "border-emerald-600 bg-emerald-600 text-white"
                      : "border-slate-300 text-slate-400")
                  }
                >
                  {reached ? <CheckCircle2 className="h-3 w-3" /> : i + 1}
                </span>
                <span
                  className={
                    current
                      ? "font-semibold text-slate-900"
                      : reached
                      ? "text-slate-700"
                      : "text-slate-400"
                  }
                >
                  {s.replace(/_/g, " ")}
                </span>
                {i < STATUS_ORDER.length - 1 && (
                  <ChevronRight className="h-3 w-3 text-slate-300" />
                )}
              </li>
            );
          })}
        </ol>
        {isFailed && (
          <p className="mt-2 text-sm text-red-600">Pipeline failed — see error below.</p>
        )}
      </CardContent>
    </Card>
  );
}
