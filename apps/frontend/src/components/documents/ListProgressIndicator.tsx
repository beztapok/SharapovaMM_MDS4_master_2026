import type { Document } from "@/types/document";

interface ListProgressIndicatorProps {
  progress: Document["parse_progress"];
}

/**
 * Phase 1 UX-polish §12.5 / FR-UX18 — compact inline indicator showing
 * parse heartbeat (X% (current/total)) right next to StatusPill on the
 * documents list view.
 *
 * Three states:
 *   * No heartbeat yet → "Starting…" muted grey, signals "wait a moment"
 *   * Heartbeat present → "16% (58/354)" blue with mini bar, signals
 *     "actively making progress"
 *   * Terminal status → caller skips rendering (this component renders
 *     unconditionally when given a parse_progress; the parent gates by
 *     ``doc.status === 'parsing'``)
 *
 * Display only — no click action, no polling. Updates by re-render
 * when ``useDocuments`` polls (3s cadence on /documents page).
 */
export function ListProgressIndicator({ progress }: ListProgressIndicatorProps) {
  if (
    progress == null ||
    progress.current == null ||
    progress.total == null ||
    progress.percent == null
  ) {
    return (
      <span
        className="inline-flex items-center text-xs text-slate-500"
        data-testid="doc-progress-starting"
      >
        Starting…
      </span>
    );
  }
  const { current, total, percent } = progress;
  return (
    <span
      className="inline-flex items-center gap-2 text-xs"
      data-testid="doc-progress-indicator"
    >
      <span className="font-mono text-slate-700">
        {percent}% <span className="text-slate-500">({current}/{total})</span>
      </span>
      <span
        className="h-1.5 w-16 overflow-hidden rounded bg-slate-200"
        aria-hidden
      >
        <span
          className="block h-full bg-slate-700 transition-all"
          style={{ width: `${percent}%` }}
        />
      </span>
    </span>
  );
}
