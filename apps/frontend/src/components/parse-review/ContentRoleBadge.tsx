import { Badge } from "@/components/ui/badge";
import { isInformationalRole, ROLE_LABELS } from "@/types/parse-review";

const SHORT_LABEL: Record<string, string> = {
  body_text: "BODY",
  table: "TBL",
  protocol: "PROT",
  faq: "FAQ",
  clinical_note: "CLIN",
  // Sprint 4.6 D-13: LLM-emitted roles now in ContentRole enum.
  section_header: "HEAD",
  caption: "CAP",
  header_footer: "HDR",
  page_number: "P#",
  watermark: "WMK",
  legal: "LEG",
  toc: "TOC",
  references: "REF",
  ack: "ACK",
  author_info: "AUTH",
  coi: "COI",
  contrib: "CONTR",
  abbreviations: "ABBR",
  submission: "SUBM",
  cover_page: "COVER",
  editorial: "ED",
};

export function roleShortLabel(role: string): string {
  return SHORT_LABEL[role] ?? role.toUpperCase().slice(0, 5);
}

interface ContentRoleBadgeProps {
  role?: string | null;
  reason?: string | null;
  confidence?: number | null;
}

export function ContentRoleBadge({ role, reason, confidence }: ContentRoleBadgeProps) {
  if (!role) return null;
  const informational = isInformationalRole(role);
  const variant = informational ? "success" : "neutral";
  const short = SHORT_LABEL[role] ?? role.toUpperCase().slice(0, 5);
  const long = ROLE_LABELS[role] ?? role;
  const tooltip = [
    `${long}${informational ? " (kept for RAG)" : " (META — excluded from RAG)"}`,
    confidence != null ? `confidence: ${(confidence * 100).toFixed(0)}%` : null,
    reason ? `reason: ${reason}` : null,
  ]
    .filter(Boolean)
    .join("\n");

  return (
    <Badge
      variant={variant}
      className={
        "shrink-0 font-mono text-[10px] " +
        (informational ? "" : "opacity-70")
      }
      title={tooltip}
    >
      {short}
    </Badge>
  );
}
