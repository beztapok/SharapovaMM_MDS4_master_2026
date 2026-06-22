import { Badge } from "@/components/ui/badge";
import type { CostEstimate, LLMSkippedReason } from "@/types/llm-curator";

interface CostEstimateBadgeProps {
  estimate: CostEstimate | null | undefined;
  skippedReason?: LLMSkippedReason | null;
  isLoading?: boolean;
  onClick?: () => void;
}

const TIER_BADGE = {
  green: { variant: "success" as const, label: "LLM auto-run" },
  amber: { variant: "warning" as const, label: "LLM auto-run ⚠" },
  red: { variant: "error" as const, label: "LLM skipped (too costly)" },
};

const SKIP_LABELS: Record<LLMSkippedReason, string> = {
  cost_too_high: "Skipped: too costly",
  user_disabled: "Skipped: curator dismissed",
  bedrock_outage: "Skipped: LLM unavailable",
};

/**
 * Phase 5 NFR-1 — 4-tier cost-preview badge for DocumentDetail.
 *
 * Visual states:
 *   * loading        → faint placeholder
 *   * skipped        → red badge with the explicit skip reason
 *   * green tier     → "LLM auto-run" + estimate
 *   * amber tier     → "LLM auto-run ⚠" + estimate + soft warning hint
 *   * red tier       → "LLM skipped (too costly)" + estimate
 *
 * The tooltip carries the full per-pass breakdown so a curator can
 * see WHY a book ended up in amber/red without opening the API.
 */
export function CostEstimateBadge({
  estimate,
  skippedReason,
  isLoading,
  onClick,
}: CostEstimateBadgeProps) {
  if (isLoading) {
    return (
      <Badge variant="default" className="font-mono text-[10px] opacity-60">
        LLM cost: …
      </Badge>
    );
  }

  // Explicit skip wins over tier display — even if the live estimate is
  // green, the document was marked skipped by curator action.
  if (skippedReason) {
    return (
      <Badge variant="error" className="font-mono text-[10px]" onClick={onClick}>
        {SKIP_LABELS[skippedReason]}
      </Badge>
    );
  }

  if (!estimate) return null;

  const { variant, label } = TIER_BADGE[estimate.tier];
  const tooltip = [
    `Estimate: $${estimate.estimate_usd.toFixed(2)} (${estimate.pages} pages × ${
      estimate.passes.length
    } passes)`,
    `  role:     $${estimate.breakdown.role_pass_usd.toFixed(2)}`,
    `  group:    $${estimate.breakdown.group_pass_usd.toFixed(2)}`,
    `  metadata: $${estimate.breakdown.metadata_pass_usd.toFixed(2)}`,
    `Tier ${estimate.tier} — ${
      estimate.will_auto_run ? "auto-runs" : "requires curator force-run"
    }`,
  ].join("\n");

  return (
    <Badge
      variant={variant}
      className={
        "font-mono text-[10px]" + (onClick ? " cursor-pointer" : "")
      }
      title={tooltip}
      onClick={onClick}
    >
      {label} (${estimate.estimate_usd.toFixed(2)})
    </Badge>
  );
}
