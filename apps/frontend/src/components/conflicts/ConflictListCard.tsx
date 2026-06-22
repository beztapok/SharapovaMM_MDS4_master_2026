/**
 * Phase 4 Sprint 4 — single row in the conflicts list.
 *
 * Renders one ConflictListItem as a clickable card linking to the detail page.
 * Auto-resolved conflicts use a muted variant (curator can override from detail).
 */

import { Link } from "react-router-dom";
import { ArrowRight, ShieldAlert, Sparkles } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { formatDate } from "@/lib/utils";
import {
  CONFLICT_STATUS_LABELS,
  CONFLICT_TYPE_LABELS,
  SEVERITY_LABELS,
  type ConflictListItem,
} from "@/api/conflicts";

function severityBadgeVariant(severity: ConflictListItem["severity"]) {
  return severity === "HITL_REQUIRED" ? "warning" : "info";
}

function statusBadgeVariant(status: ConflictListItem["status"]) {
  switch (status) {
    case "pending":
      return "warning";
    case "resolved":
      return "success";
    case "auto_resolved":
      return "info";
    case "dismissed":
      return "neutral";
    case "deferred":
      return "default";
  }
}

export function ConflictListCard({ item }: { item: ConflictListItem }) {
  const muted = item.status === "auto_resolved" || item.status === "dismissed";
  return (
    <Link
      to={`/curate/conflicts/${item.id}`}
      data-testid="conflict-card"
      data-status={item.status}
      data-severity={item.severity}
      className={
        "block rounded-lg border bg-white p-4 shadow-sm transition hover:border-slate-300 hover:shadow " +
        (muted ? "border-slate-100 opacity-70" : "border-slate-200")
      }
    >
      <div className="flex items-start justify-between gap-3">
        <div className="space-y-1">
          <div className="flex items-center gap-2 text-sm font-medium text-slate-900">
            {item.severity === "HITL_REQUIRED" ? (
              <ShieldAlert className="h-4 w-4 text-amber-600" />
            ) : (
              <Sparkles className="h-4 w-4 text-blue-500" />
            )}
            <span>{CONFLICT_TYPE_LABELS[item.type]}</span>
            <span className="text-slate-400">·</span>
            <span className="text-slate-700">{item.entity_label}: {item.entity_key}</span>
            {item.target_label && item.target_key && (
              <>
                <ArrowRight className="h-3 w-3 text-slate-400" />
                <span className="text-slate-700">
                  {item.target_label}: {item.target_key}
                </span>
              </>
            )}
          </div>
          <div className="text-xs text-slate-500">
            {item.relation_type} · created {formatDate(item.created_at)}
          </div>
        </div>
        <div className="flex flex-col items-end gap-1">
          <Badge variant={severityBadgeVariant(item.severity)}>
            {SEVERITY_LABELS[item.severity]}
          </Badge>
          <Badge variant={statusBadgeVariant(item.status)}>
            {CONFLICT_STATUS_LABELS[item.status]}
          </Badge>
        </div>
      </div>
    </Link>
  );
}
