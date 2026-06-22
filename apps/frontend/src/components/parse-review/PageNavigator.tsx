import { Check, ChevronLeft, ChevronRight, RotateCcw, ZapOff } from "lucide-react";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { useReviewPage } from "@/api/parse-review";
import { useDiscardPageOverrides } from "@/api/page-actions";
import type { ParsePage } from "@/types/parse-review";

interface PageNavigatorProps {
  pages: ParsePage[];
  currentPage: number;
  onChange: (n: number) => void;
  documentId: string;
  activePage: ParsePage | undefined;
}

/** Has the page accumulated overrides that the reviewer hasn't yet confirmed?
 *  Confirmed means reviewed_at is later than the latest override. */
function hasUnsavedOverrides(page: ParsePage): boolean {
  if (!page.last_override_at) return false;
  if (!page.reviewed_at) return true;
  return new Date(page.last_override_at) > new Date(page.reviewed_at);
}

const ISSUE_STATUSES = new Set(["error", "warning"]);

export function PageNavigator({
  pages,
  currentPage,
  onChange,
  documentId,
  activePage,
}: PageNavigatorProps) {
  const total = pages.length;
  // findLast not in TS lib es2022; reverse-iterate manually for portability.
  let prev: number | undefined;
  for (let i = pages.length - 1; i >= 0; i--) {
    if (pages[i].page_number < currentPage) {
      prev = pages[i].page_number;
      break;
    }
  }
  const next = pages.find((p) => p.page_number > currentPage)?.page_number;
  const nextIssue = pages.find(
    (p) => p.page_number > currentPage && ISSUE_STATUSES.has(p.status) && p.status !== "rejected",
  )?.page_number;

  const counts = pages.reduce<Record<string, number>>((acc, p) => {
    acc[p.status] = (acc[p.status] ?? 0) + 1;
    return acc;
  }, {});

  return (
    <Card>
      <CardContent className="flex flex-wrap items-center gap-3">
        <Button
          variant="outline"
          size="sm"
          disabled={!prev}
          onClick={() => prev && onChange(prev)}
        >
          <ChevronLeft className="h-4 w-4" /> Prev
        </Button>
        <PageJumpInput
          currentPage={currentPage}
          total={total}
          pages={pages}
          onChange={onChange}
        />
        <Button
          variant="outline"
          size="sm"
          disabled={!next}
          onClick={() => next && onChange(next)}
        >
          Next <ChevronRight className="h-4 w-4" />
        </Button>

        <div className="ml-2 hidden h-6 w-px bg-slate-200 md:block" />

        <Button
          variant="ghost"
          size="sm"
          disabled={!nextIssue}
          onClick={() => nextIssue && onChange(nextIssue)}
          title="Jump to next page with warning or error"
        >
          <ZapOff className="h-4 w-4" />
          Next issue {nextIssue ? `(p. ${nextIssue})` : ""}
        </Button>

        <div className="ml-auto flex items-center gap-3">
          {activePage && (
            <PageActionsInline
              documentId={documentId}
              page={activePage}
            />
          )}
          <div className="hidden h-6 w-px bg-slate-200 md:block" />
          <div className="flex items-center gap-2 text-xs text-slate-500">
            {counts.ok ? <span className="text-green-600">OK: {counts.ok}</span> : null}
            {counts.warning ? <span className="text-amber-600">⚠ {counts.warning}</span> : null}
            {counts.error ? <span className="text-red-600">✗ {counts.error}</span> : null}
            {counts.approved ? <span className="text-emerald-600">✓ {counts.approved}</span> : null}
            {counts.rejected ? <span className="text-red-600">⊘ {counts.rejected}</span> : null}
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

interface PageJumpInputProps {
  currentPage: number;
  total: number;
  pages: ParsePage[];
  onChange: (n: number) => void;
}

/** Jump-to-page input. Replaces the plain "Page X / Y" counter so curator
 * can type any page number and press Enter — essential for documents with
 * 1000+ pages where Next/Prev clicking is impractical (Small Animal IM
 * Sprint 4.5 ask). Clamps to [1, total] and snaps to the nearest actually-
 * parsed page if the requested page wasn't extracted (extremely rare —
 * happens only when a page failed and got skipped). */
function PageJumpInput({
  currentPage,
  total,
  pages,
  onChange,
}: PageJumpInputProps) {
  const [draft, setDraft] = useState<string>(String(currentPage));

  // Sync the input value when the parent navigates by Prev/Next or by
  // "Next issue" button — otherwise the field would lag behind.
  useEffect(() => {
    setDraft(String(currentPage));
  }, [currentPage]);

  const submit = () => {
    const n = Number.parseInt(draft, 10);
    if (!Number.isFinite(n) || total === 0) {
      setDraft(String(currentPage));
      return;
    }
    const clamped = Math.min(Math.max(n, 1), total);
    // Snap to the closest actually-parsed page (defensive: if a page
    // failed parsing and is missing, jump to the next valid one).
    const exact = pages.find((p) => p.page_number === clamped);
    if (exact) {
      onChange(clamped);
      return;
    }
    const next = pages.find((p) => p.page_number >= clamped);
    const target = next ?? pages[pages.length - 1];
    if (target) {
      onChange(target.page_number);
      setDraft(String(target.page_number));
    } else {
      setDraft(String(currentPage));
    }
  };

  return (
    <div className="flex items-center gap-1.5 text-sm text-slate-700">
      <span>Page</span>
      <input
        type="number"
        min={1}
        max={total || undefined}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={submit}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            submit();
          }
        }}
        className="h-7 w-16 rounded border border-slate-300 px-2 text-center text-sm font-semibold text-slate-900 focus:border-slate-500 focus:outline-none"
        title="Type a page number and press Enter to jump there"
        data-testid="page-jump-input"
        aria-label={`Current page ${currentPage} of ${total}`}
      />
      <span>/ {total || "—"}</span>
    </div>
  );
}

interface PageActionsInlineProps {
  documentId: string;
  page: ParsePage;
}

/** Two inline buttons for the current page: Accept (save & confirm) and
 *  Discard (revert all reviewer overrides). Visibility is contextual — see
 *  specs/phase-1-ux-polish/spec.md §FR-UX4. */
function PageActionsInline({ documentId, page }: PageActionsInlineProps) {
  const review = useReviewPage(documentId);
  const discard = useDiscardPageOverrides(documentId);

  const unsaved = hasUnsavedOverrides(page);
  const isConfirmed = !!page.reviewed_at && !unsaved;
  const busy = review.isPending || discard.isPending;

  const onAccept = () => {
    review.mutate({
      page_number: page.page_number,
      payload: { status: "approved", reviewer_note: null },
    });
  };

  const onDiscard = () => {
    if (!window.confirm("Discard unsaved changes on this page?")) return;
    discard.mutate(page.page_number);
  };

  return (
    <div className="flex items-center gap-2">
      {unsaved && (
        <Button
          variant="outline"
          size="sm"
          onClick={onDiscard}
          disabled={busy}
          title="Roll back all unsaved overrides on this page"
        >
          <RotateCcw className="h-4 w-4" />
          Discard changes
        </Button>
      )}
      <Button
        variant={isConfirmed ? "outline" : "primary"}
        size="sm"
        onClick={onAccept}
        disabled={busy || isConfirmed}
        title={
          isConfirmed
            ? "Already confirmed — make a change to re-accept"
            : unsaved
              ? "Save your changes and mark page as confirmed"
              : "Mark page as reviewed"
        }
      >
        <Check className="h-4 w-4" />
        {isConfirmed ? "Confirmed" : "Accept changes"}
      </Button>
    </div>
  );
}
