/**
 * Phase 4 Sprint 4 — /curate/conflicts/:id detail page.
 *
 * Layout:
 *   - Header (type · severity · status)
 *   - Side-by-side ConflictSidePanel components
 *   - BilateralResolutionForm (or terminal-state banner if already resolved/dismissed)
 *
 * Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-8 Detail view.
 */

import { Link, useParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, ShieldAlert, Sparkles } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { BilateralResolutionForm } from "@/components/conflicts/BilateralResolutionForm";
import { ConflictSidePanel } from "@/components/conflicts/ConflictSidePanel";
import {
  CONFLICT_STATUS_LABELS,
  CONFLICT_TYPE_LABELS,
  SEVERITY_LABELS,
  useConflictDetail,
} from "@/api/conflicts";

export function CurateConflictDetailPage() {
  const { id = "" } = useParams<{ id: string }>();
  const { data, isLoading, error } = useConflictDetail(id);

  return (
    <div className="space-y-6">
      <Link
        to="/curate/conflicts"
        className="inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-900"
      >
        <ArrowLeft className="h-4 w-4" />
        Back to conflicts
      </Link>

      {isLoading && (
        <div className="rounded-lg border border-slate-200 bg-white p-6 text-center text-slate-500">
          Loading…
        </div>
      )}
      {error && (
        <div className="rounded-lg border border-red-200 bg-red-50 p-6 text-red-700">
          {(error as Error).message}
        </div>
      )}

      {data && (
        <>
          <Card>
            <CardHeader>
              <div className="flex flex-wrap items-center gap-3">
                <CardTitle className="flex items-center gap-2">
                  {data.severity === "HITL_REQUIRED" ? (
                    <ShieldAlert className="h-5 w-5 text-amber-600" />
                  ) : (
                    <Sparkles className="h-5 w-5 text-blue-500" />
                  )}
                  {CONFLICT_TYPE_LABELS[data.type]}
                </CardTitle>
                <Badge variant={data.severity === "HITL_REQUIRED" ? "warning" : "info"}>
                  {SEVERITY_LABELS[data.severity]}
                </Badge>
                <Badge
                  variant={
                    data.status === "pending"
                      ? "warning"
                      : data.status === "resolved"
                      ? "success"
                      : data.status === "auto_resolved"
                      ? "info"
                      : "neutral"
                  }
                  data-testid="conflict-status-badge"
                >
                  {CONFLICT_STATUS_LABELS[data.status]}
                </Badge>
              </div>
            </CardHeader>
            <CardContent>
              <div className="flex flex-wrap items-center gap-2 text-sm text-slate-700">
                <span className="font-medium">{data.entity_label}</span>
                <span className="text-slate-400">·</span>
                <span data-testid="conflict-entity-key">{data.entity_key}</span>
                {data.target_label && data.target_key && (
                  <>
                    <ArrowRight className="h-3 w-3 text-slate-400" />
                    <span className="font-medium">{data.target_label}</span>
                    <span className="text-slate-400">·</span>
                    <span>{data.target_key}</span>
                  </>
                )}
                <span className="ml-3 text-xs text-slate-500">
                  relation: <code>{data.relation_type}</code>
                </span>
              </div>
            </CardContent>
          </Card>

          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <ConflictSidePanel side="existing" snapshot={data.existing} />
            <ConflictSidePanel side="incoming" snapshot={data.incoming} />
          </div>

          <BilateralResolutionForm conflict={data} />
        </>
      )}
    </div>
  );
}
