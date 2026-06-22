import {
  CheckCircle2,
  CircleDashed,
  CircleSlash,
  ShieldCheck,
  ShieldX,
  ThumbsDown,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import type { ValidationStatus } from "@/types/chunk";

const CFG: Record<
  ValidationStatus,
  {
    variant: "default" | "info" | "warning" | "success" | "error" | "neutral";
    Icon: typeof CircleDashed;
    label: string;
  }
> = {
  pending: { variant: "neutral", Icon: CircleDashed, label: "Pending" },
  needs_review: { variant: "warning", Icon: ShieldX, label: "Needs review" },
  approved: { variant: "success", Icon: ShieldCheck, label: "Approved" },
  rejected: { variant: "error", Icon: ThumbsDown, label: "Rejected" },
  error: { variant: "error", Icon: CircleSlash, label: "Error" },
};

export function ValidationStatusBadge({
  status,
  className,
}: {
  status: ValidationStatus;
  className?: string;
}) {
  const cfg = CFG[status] ?? CFG.pending;
  const Icon = cfg.Icon;
  return (
    <Badge variant={cfg.variant} className={className}>
      <Icon className="mr-1 h-3 w-3" />
      {cfg.label}
    </Badge>
  );
}

export const APPROVED_ICON = CheckCircle2;
