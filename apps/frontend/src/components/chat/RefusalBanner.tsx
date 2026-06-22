import { AlertTriangle, HelpCircle, MapPin, ShieldOff } from "lucide-react";
import type { RefusalReason } from "@/api/agent";

interface Props {
  reason: RefusalReason;
  message: string;
}

/**
 * Visually-distinct alert that replaces the normal assistant bubble
 * when the agent refused. Color + icon reinforce why it's not a regular
 * answer — operator must NOT misread "Інформація відсутня" as a hedged yes.
 */
export function RefusalBanner({ reason, message }: Props) {
  const cfg = REASON_STYLES[reason];
  const Icon = cfg.icon;
  return (
    <div
      className={`rounded-lg border ${cfg.border} ${cfg.bg} p-4`}
      role="alert"
      data-testid="refusal-banner"
      data-reason={reason}
    >
      <div className="flex items-start gap-3">
        <Icon className={`mt-0.5 h-5 w-5 flex-shrink-0 ${cfg.icon_color}`} />
        <div className="flex-1">
          <div className={`mb-1 text-xs font-semibold uppercase tracking-wide ${cfg.label_color}`}>
            {cfg.label}
          </div>
          <div className="whitespace-pre-wrap text-sm text-slate-800">{message}</div>
        </div>
      </div>
    </div>
  );
}

const REASON_STYLES: Record<RefusalReason, {
  label: string;
  icon: typeof AlertTriangle;
  border: string;
  bg: string;
  icon_color: string;
  label_color: string;
}> = {
  clarify: {
    label: "Clarification needed",
    icon: HelpCircle,
    border: "border-blue-200",
    bg: "bg-blue-50",
    icon_color: "text-blue-600",
    label_color: "text-blue-700",
  },
  no_data: {
    label: "No data in corpus",
    icon: AlertTriangle,
    border: "border-amber-200",
    bg: "bg-amber-50",
    icon_color: "text-amber-600",
    label_color: "text-amber-700",
  },
  no_species: {
    label: "Species not covered",
    icon: MapPin,
    border: "border-amber-200",
    bg: "bg-amber-50",
    icon_color: "text-amber-600",
    label_color: "text-amber-700",
  },
  grounded: {
    label: "Cannot ground answer",
    icon: ShieldOff,
    border: "border-rose-200",
    bg: "bg-rose-50",
    icon_color: "text-rose-600",
    label_color: "text-rose-700",
  },
};
