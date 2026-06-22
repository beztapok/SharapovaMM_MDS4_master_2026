import { FileText, ScanSearch } from "lucide-react";
import { Badge } from "@/components/ui/badge";

interface PdfTypeBadgeProps {
  /** True = OCR was applied (scan-PDF), False = OCR skipped (text-PDF),
   * null = detector hasn't run yet (parsing in progress or pre-§13 doc). */
  parseOcrUsed: boolean | null | undefined;
  /** Human-readable explanation surfaced as tooltip. */
  detectionReason: string | null | undefined;
}

/**
 * Phase 1 UX-polish §13 / FR-UX14 — PDF type badge for DocumentDetail.
 *
 * Three states:
 *   * null — detector hasn't classified yet. Render nothing (parsing
 *     in progress) so the page doesn't show a misleading "unknown" pill.
 *   * False — text-PDF, OCR skipped (fast path, green tint).
 *   * True — scan-PDF, OCR applied (slow path, amber tint).
 *
 * Tooltip carries the full reason (e.g. "12/20 sampled pages have ≥500
 * chars — TEXT-PDF, OCR skipped") so curators understand why each
 * document took the path it did.
 */
export function PdfTypeBadge({
  parseOcrUsed,
  detectionReason,
}: PdfTypeBadgeProps) {
  if (parseOcrUsed === null || parseOcrUsed === undefined) {
    return null;
  }

  const isTextPdf = parseOcrUsed === false;
  return (
    <Badge
      variant={isTextPdf ? "success" : "warning"}
      className="inline-flex items-center gap-1 font-mono text-[10px]"
      title={detectionReason ?? undefined}
    >
      {isTextPdf ? (
        <FileText className="h-3 w-3" />
      ) : (
        <ScanSearch className="h-3 w-3" />
      )}
      {isTextPdf ? "Text PDF · OCR skipped" : "Scan PDF · OCR applied"}
    </Badge>
  );
}
