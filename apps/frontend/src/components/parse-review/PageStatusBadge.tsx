import {
  CheckCircle2,
  CircleHelp,
  CircleSlash,
  ShieldCheck,
  ThumbsDown,
  TriangleAlert,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import type { PageStatus } from "@/types/parse-review";

const CFG: Record<
  PageStatus,
  { variant: "default" | "info" | "warning" | "success" | "error" | "neutral"; Icon: typeof CircleHelp; label: string }
> = {
  pending: { variant: "neutral", Icon: CircleHelp, label: "Pending" },
  ok: { variant: "success", Icon: CheckCircle2, label: "OK" },
  warning: { variant: "warning", Icon: TriangleAlert, label: "Warning" },
  error: { variant: "error", Icon: CircleSlash, label: "Error" },
  approved: { variant: "success", Icon: ShieldCheck, label: "Approved" },
  rejected: { variant: "error", Icon: ThumbsDown, label: "Rejected" },
};

export function PageStatusBadge({
  status,
  className,
  showIcon = true,
}: {
  status: PageStatus;
  className?: string;
  showIcon?: boolean;
}) {
  const cfg = CFG[status];
  const Icon = cfg.Icon;
  return (
    <Badge variant={cfg.variant} className={className}>
      {showIcon ? <Icon className="mr-1 h-3 w-3" /> : null}
      {cfg.label}
    </Badge>
  );
}
