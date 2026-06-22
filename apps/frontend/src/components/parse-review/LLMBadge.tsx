import { Badge } from "@/components/ui/badge";

interface LLMBadgeProps {
  llmRole?: string | null;
  llmConfidence?: number | null;
  llmReason?: string | null;
  llmDisagreesWithHeuristic?: boolean;
  llmNeedsReview?: boolean;
  llmAutoApplied?: boolean;
  heuristicRole?: string | null;
}

/**
 * Phase 5 Sprint 4.5 pivot — LLM-authoritative info indicator.
 *
 * Previously (Sprint 4): «click to Accept LLM» CTA. NOW: data indicator
 * showing what the chunker WILL do automatically. Curator overrides
 * per-element via existing ElementInclusionToggle / ElementTypeSelector
 * only when LLM явно ошиблась.
 *
 * Three states:
 *   * No verdict yet → renders nothing.
 *   * Auto-applied (confidence ≥ 0.85)
 *       — Agreement with heuristic: faint green «LLM ✓»
 *       — Disagreement with heuristic: amber «LLM ↻ {role}» — chunker
 *         will use LLM's role. Curator can override if wrong.
 *   * Needs review (confidence < 0.85): red «LLM ? {role}» — chunker
 *     falls back to heuristic; curator should decide.
 */
export function LLMBadge({
  llmRole,
  llmConfidence,
  llmReason,
  llmDisagreesWithHeuristic,
  llmAutoApplied,
  heuristicRole,
}: LLMBadgeProps) {
  if (!llmRole) return null;

  let variant: "success" | "warning" | "error" = "success";
  let label = "LLM ✓";
  if (!llmAutoApplied) {
    // Below auto-apply threshold — chunker uses heuristic, curator decides.
    variant = "error";
    label = `LLM ? ${llmRole}`;
  } else if (llmDisagreesWithHeuristic) {
    // Applied but flipped heuristic → audit-visible amber.
    variant = "warning";
    label = `LLM ↻ ${llmRole}`;
  }

  const confPct =
    llmConfidence != null ? `${(llmConfidence * 100).toFixed(0)}%` : "n/a";
  const tooltip = [
    `LLM verdict: ${llmRole} (confidence ${confPct})`,
    heuristicRole ? `Heuristic was: ${heuristicRole}` : null,
    llmAutoApplied
      ? "Auto-applied by chunker (confidence ≥ 0.85)"
      : "NOT auto-applied — curator decides (low confidence)",
    llmReason ? `Reason: ${llmReason}` : null,
  ]
    .filter(Boolean)
    .join("\n");

  return (
    <Badge
      variant={variant}
      className="shrink-0 font-mono text-[10px]"
      title={tooltip}
    >
      {label}
    </Badge>
  );
}
