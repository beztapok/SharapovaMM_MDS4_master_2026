import { Filter } from "lucide-react";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { ROLE_LABELS, isInformationalRole } from "@/types/parse-review";

interface Props {
  classification?: {
    status?: string;
    detail?: string;
    breakdown?: Record<string, number>;
    informational_count?: number;
    meta_count?: number;
    low_confidence_count?: number;
  };
}

export function ContentClassificationCard({ classification }: Props) {
  if (!classification || !classification.detail) return null;

  const breakdown = classification.breakdown ?? {};
  const total =
    (classification.informational_count ?? 0) + (classification.meta_count ?? 0);

  const sortedRoles = Object.entries(breakdown).sort((a, b) => b[1] - a[1]);
  const informationalRoles = sortedRoles.filter(([r]) => isInformationalRole(r));
  const metaRoles = sortedRoles.filter(([r]) => !isInformationalRole(r));

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Filter className="h-4 w-4" /> Content Classification
        </CardTitle>
        <CardDescription>
          Content-type breakdown for this document — glance to spot
          mis-classified META vs body text. Only{" "}
          <span className="font-medium text-emerald-700">informational</span>{" "}
          elements reach the knowledge base.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="grid grid-cols-3 gap-3">
          <Tile
            label="Total elements"
            value={total}
            tone="neutral"
          />
          <Tile
            label="Informational (chunked)"
            value={classification.informational_count ?? 0}
            tone="ok"
          />
          <Tile
            label="META (filtered)"
            value={classification.meta_count ?? 0}
            tone="meta"
          />
        </div>

        {sortedRoles.length > 0 && (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <RoleColumn
              title="Kept for RAG"
              tone="ok"
              roles={informationalRoles}
            />
            <RoleColumn
              title="Filtered out"
              tone="meta"
              roles={metaRoles}
            />
          </div>
        )}

        {(classification.low_confidence_count ?? 0) > 0 && (
          <div className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-700">
            {classification.low_confidence_count} element(s) classified with
            low confidence (&lt;80%) — review the per-page Raw elements
            details for the badges marked with reduced opacity.
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function Tile({
  label,
  value,
  tone,
}: {
  label: string;
  value: number;
  tone: "neutral" | "ok" | "meta";
}) {
  const cls = {
    neutral: "border-slate-200",
    ok: value > 0 ? "border-emerald-200 bg-emerald-50" : "border-slate-200",
    meta: value > 0 ? "border-slate-300 bg-slate-100" : "border-slate-200",
  }[tone];
  return (
    <div className={`rounded-md border p-3 ${cls}`}>
      <div className="text-xs uppercase tracking-wide text-slate-500">
        {label}
      </div>
      <div className="mt-1 text-2xl font-semibold text-slate-900">{value}</div>
    </div>
  );
}

function RoleColumn({
  title,
  tone,
  roles,
}: {
  title: string;
  tone: "ok" | "meta";
  roles: Array<[string, number]>;
}) {
  if (roles.length === 0) {
    return (
      <div className="rounded-md border border-dashed border-slate-200 p-3 text-xs text-slate-400">
        <div className="mb-1 text-[10px] font-semibold uppercase tracking-wide">
          {title}
        </div>
        none
      </div>
    );
  }
  return (
    <div className="rounded-md border border-slate-200 p-3">
      <div className="mb-2 text-[10px] font-semibold uppercase tracking-wide text-slate-500">
        {title}
      </div>
      <ul className="space-y-1 text-sm">
        {roles.map(([role, count]) => (
          <li key={role} className="flex items-center justify-between">
            <span
              className={
                "rounded px-1.5 py-0.5 text-xs " +
                (tone === "ok"
                  ? "bg-emerald-100 text-emerald-800"
                  : "bg-slate-200 text-slate-700")
              }
            >
              {ROLE_LABELS[role] ?? role}
            </span>
            <span className="font-mono text-xs text-slate-700">{count}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
