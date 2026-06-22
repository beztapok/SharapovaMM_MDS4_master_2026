/**
 * Phase 4 Sprint 5 — one cluster of similar entity values awaiting approval.
 *
 * Shows: kind icon × suggested canonical × member list (with frequency
 * + a few sample chunk ids) × per-member checkbox × Approve / Reject /
 * Override-canonical actions.
 *
 * Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10 + UC4.
 */

import { useEffect, useMemo, useState } from "react";
import { Pill, Tag } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  KIND_LABELS,
  SUGGESTION_STATUS_LABELS,
  useApproveSuggestion,
  useRejectSuggestion,
  type TaxonomySuggestionListItem,
  type TaxonomySuggestionDetail,
} from "@/api/taxonomy";
import { EditCanonicalDialog } from "./EditCanonicalDialog";

interface Props {
  item: TaxonomySuggestionListItem;
  detail: TaxonomySuggestionDetail | undefined;
}

function statusBadgeVariant(status: TaxonomySuggestionListItem["status"]) {
  switch (status) {
    case "pending":
      return "warning";
    case "approved":
      return "success";
    case "rejected":
      return "neutral";
    case "archived":
      return "default";
  }
}

export function ClusterCard({ item, detail }: Props) {
  const [canonical, setCanonical] = useState(item.suggested_canonical);
  // members_to_alias — initially all member values; curator can untick.
  const allMemberValues = useMemo(
    () => (detail?.members ?? []).map((m) => m.value),
    [detail?.members],
  );
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [editOpen, setEditOpen] = useState(false);
  const [rejectMode, setRejectMode] = useState(false);
  const [rejectNote, setRejectNote] = useState("");
  const [serverError, setServerError] = useState<string | null>(null);

  // Seed picked exactly once when detail first arrives. useEffect so we
  // don't call setState during render (React warns + it can desync).
  const [pickedSeeded, setPickedSeeded] = useState(false);
  useEffect(() => {
    if (!pickedSeeded && allMemberValues.length > 0) {
      setPicked(new Set(allMemberValues));
      setPickedSeeded(true);
    }
  }, [allMemberValues, pickedSeeded]);

  const approve = useApproveSuggestion(item.id);
  const reject = useRejectSuggestion(item.id);
  const pending = approve.isPending || reject.isPending;

  function togglePicked(value: string) {
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(value)) next.delete(value);
      else next.add(value);
      return next;
    });
  }

  function handleApprove() {
    setServerError(null);
    if (picked.size === 0) {
      setServerError("Select at least one member to alias.");
      return;
    }
    approve.mutate(
      {
        canonical: canonical.trim(),
        members_to_alias: Array.from(picked),
      },
      {
        onError: (err) => setServerError((err as Error).message),
      },
    );
  }

  function handleReject() {
    setServerError(null);
    if (!rejectNote.trim()) {
      setServerError("Provide a rejection note (why isn't this a real cluster?).");
      return;
    }
    reject.mutate(
      { note: rejectNote.trim() },
      { onError: (err) => setServerError((err as Error).message) },
    );
  }

  const terminal = item.status !== "pending";

  return (
    <div
      data-testid="cluster-card"
      data-suggestion-id={item.id}
      data-kind={item.kind}
      data-status={item.status}
      className={
        "space-y-3 rounded-lg border bg-white p-4 shadow-sm " +
        (terminal ? "border-slate-100 opacity-70" : "border-slate-200")
      }
    >
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          {item.kind === "drug" ? (
            <Pill className="h-4 w-4 text-emerald-600" />
          ) : (
            <Tag className="h-4 w-4 text-indigo-600" />
          )}
          <span className="text-sm font-medium uppercase tracking-wide text-slate-500">
            {KIND_LABELS[item.kind]}
          </span>
          <Badge variant={statusBadgeVariant(item.status)} data-testid="cluster-status">
            {SUGGESTION_STATUS_LABELS[item.status]}
          </Badge>
        </div>
        <div className="flex items-center gap-3 text-xs text-slate-500">
          <span>{item.member_count} members</span>
          <span>·</span>
          <span>{item.total_occurrences} occurrences</span>
          <span>·</span>
          <span>{item.source_doc_count} doc{item.source_doc_count !== 1 && "s"}</span>
        </div>
      </header>

      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium text-slate-700">Canonical:</span>
        <code
          className="rounded bg-slate-100 px-2 py-0.5 font-mono text-xs"
          data-testid="canonical-display"
        >
          {canonical}
        </code>
        {!terminal && (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={() => setEditOpen(true)}
            data-testid="edit-canonical-open"
          >
            Override…
          </Button>
        )}
      </div>

      {detail ? (
        <div className="space-y-2 rounded-md border border-slate-100 bg-slate-50 p-3">
          <div className="text-xs font-medium uppercase tracking-wide text-slate-500">
            Members to alias
          </div>
          <ul className="space-y-1" data-testid="member-list">
            {detail.members.map((m) => (
              <li key={m.value} className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={picked.has(m.value)}
                  onChange={() => togglePicked(m.value)}
                  data-testid={`member-${m.value.replace(/[^a-z0-9]+/gi, "-")}`}
                  disabled={terminal}
                />
                <code className="rounded bg-white px-2 py-0.5 font-mono text-xs">
                  {m.value}
                </code>
                <span className="text-xs text-slate-500">×{m.count}</span>
                {m.sample_chunk_ids.length > 0 && (
                  <span className="text-[10px] text-slate-400">
                    e.g. {m.sample_chunk_ids[0].slice(0, 8)}…
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <div className="text-sm text-slate-500">Loading members…</div>
      )}

      {terminal && item.approved_canonical && (
        <div className="rounded bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
          Approved as <code className="font-mono">{item.approved_canonical}</code>
        </div>
      )}

      {serverError && (
        <p className="text-sm text-red-600" data-testid="cluster-error">
          {serverError}
        </p>
      )}

      {!terminal && !rejectMode && (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            onClick={handleApprove}
            disabled={pending || picked.size === 0}
            data-testid="approve-cluster"
          >
            {approve.isPending ? "Approving…" : `Approve (${picked.size})`}
          </Button>
          <Button
            type="button"
            variant="outline"
            onClick={() => setRejectMode(true)}
            disabled={pending}
            data-testid="reject-cluster"
          >
            Reject
          </Button>
        </div>
      )}

      {!terminal && rejectMode && (
        <div className="space-y-2 rounded border border-slate-200 bg-slate-50 p-3">
          <Textarea
            rows={2}
            maxLength={1000}
            placeholder="Required — explain why this isn't a real cluster (e.g. 'distinct conditions, mining over-grouped')"
            value={rejectNote}
            onChange={(e) => setRejectNote(e.target.value)}
            data-testid="reject-note"
          />
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="danger"
              onClick={handleReject}
              disabled={pending}
              data-testid="reject-confirm"
            >
              {reject.isPending ? "Rejecting…" : "Confirm reject"}
            </Button>
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                setRejectMode(false);
                setRejectNote("");
                setServerError(null);
              }}
            >
              Cancel
            </Button>
          </div>
        </div>
      )}

      <EditCanonicalDialog
        open={editOpen}
        initial={canonical}
        onCancel={() => setEditOpen(false)}
        onSave={(v) => {
          setCanonical(v);
          setEditOpen(false);
        }}
      />
    </div>
  );
}
