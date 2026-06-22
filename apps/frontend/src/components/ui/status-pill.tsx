import {
  CheckCircle2,
  CircleDashed,
  Clock,
  Cog,
  FileSearch,
  ShieldCheck,
  TriangleAlert,
  Upload,
  XCircle,
} from "lucide-react";
import { Badge } from "./badge";
import { STATUS_LABELS, type ProcessingStatus } from "@/types/document";

const STATUS_CONFIG: Record<
  ProcessingStatus,
  {
    variant: "default" | "info" | "warning" | "success" | "error" | "neutral";
    Icon: typeof Clock;
  }
> = {
  pending: { variant: "neutral", Icon: Clock },
  parsing: { variant: "info", Icon: Cog },
  parsed: { variant: "info", Icon: FileSearch },
  parse_reviewing: { variant: "warning", Icon: FileSearch },
  parse_approved: { variant: "success", Icon: ShieldCheck },
  chunking: { variant: "info", Icon: Cog },
  chunked: { variant: "info", Icon: CircleDashed },
  validated: { variant: "success", Icon: CheckCircle2 },
  pushed: { variant: "success", Icon: Upload },
  failed: { variant: "error", Icon: XCircle },
};

export interface StatusPillProps {
  status: ProcessingStatus;
  className?: string;
  showIcon?: boolean;
}

export function StatusPill({ status, className, showIcon = true }: StatusPillProps) {
  const cfg = STATUS_CONFIG[status] ?? {
    variant: "default" as const,
    Icon: TriangleAlert,
  };
  const Icon = cfg.Icon;
  return (
    <Badge variant={cfg.variant} className={className}>
      {showIcon ? <Icon className="mr-1 h-3 w-3" /> : null}
      {STATUS_LABELS[status]}
    </Badge>
  );
}
