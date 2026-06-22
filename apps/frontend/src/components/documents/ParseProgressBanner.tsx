import { AlertTriangle, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { useParseProgress, useReconcileParsing } from "@/api/documents";

interface ParseProgressBannerProps {
  documentId: string;
  /** Document status from the parent query — drives whether we render
   * at all. Compared against 'parsing' to avoid rendering on terminal
   * states. */
  documentStatus: string;
}

/** Phase 1 UX-polish FR-UX12 + FR-UX13 — live progress + stuck-banner.
 *
 * Visible only while ``documentStatus === 'parsing'``. Three states:
 *
 *   * **Fresh / running** (heartbeat < 5 min) — slate progress bar
 *     "Parsing page X of Y · last heartbeat 12s ago".
 *   * **Warning** (heartbeat 5-30 min) — amber tint on the timestamp
 *     to signal something might be wrong but worker could still be
 *     mid-page.
 *   * **Stuck** (`is_stuck=true`, heartbeat > 30 min, no active task) —
 *     red border + "Worker likely died. [Mark failed and retry]"
 *     button that calls ``POST /reconcile-parsing``.
 */
export function ParseProgressBanner({
  documentId,
  documentStatus,
}: ParseProgressBannerProps) {
  const { data, isLoading } = useParseProgress(documentId, {
    enabled: documentStatus === "parsing",
  });
  const reconcile = useReconcileParsing(documentId);

  if (documentStatus !== "parsing") return null;

  if (isLoading || !data) {
    return (
      <Card>
        <CardContent className="flex items-center gap-2 py-3 text-sm text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin" />
          Loading parse status…
        </CardContent>
      </Card>
    );
  }

  const percent = data.percent ?? 0;
  const secs = data.seconds_since_heartbeat ?? null;
  const isStuck = data.is_stuck;
  const isWarning =
    !isStuck && secs != null && secs > 300 && documentStatus === "parsing";

  const tsLabel =
    secs == null
      ? "no heartbeat yet"
      : secs < 60
        ? `${Math.floor(secs)}s ago`
        : secs < 3600
          ? `${Math.floor(secs / 60)} min ago`
          : `${Math.floor(secs / 3600)}h ${Math.floor((secs % 3600) / 60)}m ago`;

  return (
    <Card
      className={
        isStuck
          ? "border-red-300 bg-red-50"
          : isWarning
            ? "border-amber-300 bg-amber-50"
            : ""
      }
    >
      <CardContent className="space-y-3 py-3">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-sm">
            {isStuck ? (
              <AlertTriangle className="h-4 w-4 text-red-600" />
            ) : (
              <Loader2 className="h-4 w-4 animate-spin text-slate-500" />
            )}
            <span
              className={
                isStuck ? "font-medium text-red-700" : "text-slate-700"
              }
            >
              {isStuck ? (
                <>
                  Parsing stuck — worker likely died (no heartbeat for{" "}
                  {tsLabel}).
                </>
              ) : data.current != null && data.total ? (
                <>
                  Parsing page <strong>{data.current}</strong> of{" "}
                  <strong>{data.total}</strong> · last heartbeat{" "}
                  <span
                    className={
                      isWarning ? "font-medium text-amber-700" : "text-slate-500"
                    }
                  >
                    {tsLabel}
                  </span>
                </>
              ) : (
                <>Starting parse… last heartbeat {tsLabel}</>
              )}
            </span>
          </div>
          {isStuck && (
            <Button
              variant="danger"
              size="sm"
              onClick={() => {
                if (
                  window.confirm(
                    "Mark this document as failed? You can delete it and re-upload to retry.",
                  )
                ) {
                  reconcile.mutate();
                }
              }}
              disabled={reconcile.isPending}
              data-testid="reconcile-parsing"
            >
              {reconcile.isPending
                ? "Marking failed…"
                : "Mark failed and retry"}
            </Button>
          )}
        </div>

        {/* Progress bar — hidden when stuck so the red banner reads as
            the primary signal, not a noisy multi-state UI. */}
        {!isStuck && data.total ? (
          <div className="h-1.5 w-full overflow-hidden rounded bg-slate-200">
            <div
              className={
                "h-full transition-all " +
                (isWarning ? "bg-amber-500" : "bg-slate-700")
              }
              style={{ width: `${percent}%` }}
            />
          </div>
        ) : null}

        {reconcile.error && (
          <p className="text-xs text-red-700">
            Reconcile failed: {String(reconcile.error)}
          </p>
        )}
      </CardContent>
    </Card>
  );
}
