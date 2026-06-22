import { useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { useDocuments } from "@/api/documents";
import { useToast } from "@/components/ui/toast";
import type { Document } from "@/types/document";

// Phase 1 UX-polish §12.5 / FR-UX19 — detect document state transitions
// and fire toast notifications globally (mounted on AppShell so curator
// gets notified regardless of which page they're on).
//
// Builds on the existing 5-sec poll via React Query (useDocuments). On
// each refetch, compares the current snapshot to the previous one and
// emits a toast for transitions we care about:
//
//   * parsing → parsed → 🟢 success toast
//   * parsing → failed → 🔴 error toast
//   * is_stuck false → true → 🟡 warning toast
//
// Dedup: ToastProvider already dedupes by id. We use deterministic IDs
// ``{doc.id}:{transition_kind}`` so the same transition can't fire
// twice (e.g. if user refreshes the page, the toast won't re-spawn).
//
// First poll (no previous state) is silent — only transitions matter,
// not initial state. Otherwise on every page load the curator would
// see toasts for every doc that's been parsed at any point in history.

type DocSnapshot = {
  id: string;
  title: string;
  status: string;
  is_stuck: boolean;
  error: string | null;
};

function snapshot(docs: Document[]): Map<string, DocSnapshot> {
  const map = new Map<string, DocSnapshot>();
  for (const d of docs) {
    map.set(d.id, {
      id: d.id,
      title: d.title,
      status: d.status,
      is_stuck: d.is_stuck,
      error: d.error,
    });
  }
  return map;
}

export function useDocumentTransitionToasts() {
  // Modest polling cadence — the documents list page already polls at
  // 3 sec when active; the AppShell-level hook uses 5 sec so we don't
  // double the load when /documents is open (React Query shares the
  // cache across hooks with the same queryKey, but each setInterval is
  // independent).
  const { data } = useDocuments({ pollMs: 5000 });
  const toast = useToast();
  const navigate = useNavigate();

  // Holds the previous snapshot. Updated AFTER each compare so we always
  // diff against the latest known state. ``null`` on first run.
  const prevRef = useRef<Map<string, DocSnapshot> | null>(null);

  useEffect(() => {
    if (!data) return;
    const current = snapshot(data.items);
    const prev = prevRef.current;
    prevRef.current = current;

    // First poll: just record state, do NOT fire toasts (avoids spam
    // on every page load showing every historical transition).
    if (prev === null) return;

    for (const [id, now] of current.entries()) {
      const before = prev.get(id);
      if (!before) continue; // newly-uploaded doc — silent on appearance

      // Terminal-state transitions from parsing.
      if (before.status === "parsing" && now.status === "parsed") {
        toast.push({
          id: `${id}:parsed`,
          kind: "success",
          title: `${now.title} finished parsing`,
          description: "Open to start parse review.",
          action: {
            label: "Open",
            onClick: () => navigate(`/documents/${id}`),
          },
        });
        continue;
      }

      if (before.status === "parsing" && now.status === "failed") {
        const reason = now.error ? now.error.slice(0, 120) : "Unknown error";
        toast.push({
          id: `${id}:failed`,
          kind: "error",
          title: `${now.title} parsing failed`,
          description: reason,
          action: {
            label: "Open",
            onClick: () => navigate(`/documents/${id}`),
          },
        });
        continue;
      }

      // Soft-stuck transition (still parsing, just heartbeat went stale).
      if (!before.is_stuck && now.is_stuck && now.status === "parsing") {
        toast.push({
          id: `${id}:stuck`,
          kind: "warning",
          title: `${now.title} parsing stuck`,
          description: "Worker likely died. Open to retry or mark failed.",
          action: {
            label: "Open",
            onClick: () => navigate(`/documents/${id}`),
          },
        });
      }
    }
  }, [data, toast, navigate]);
}
