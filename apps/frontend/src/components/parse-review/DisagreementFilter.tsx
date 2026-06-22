export type DisagreementFilterValue =
  | "all"
  | "auto_applied"
  | "needs_review"
  | "overridden";

interface DisagreementFilterProps {
  value: DisagreementFilterValue;
  onChange: (next: DisagreementFilterValue) => void;
  className?: string;
}

// Phase 5 Sprint 4.5 pivot — LLM is authoritative for data engineering
// decisions, so filter semantics shift from «accept/reject» to «what
// kind of curator attention is needed».
const OPTIONS: { value: DisagreementFilterValue; label: string }[] = [
  { value: "all", label: "All" },
  { value: "auto_applied", label: "LLM auto-applied" },
  { value: "needs_review", label: "Needs my review" },
  { value: "overridden", label: "Overridden by me" },
];

/**
 * Phase 5 FR-5 — filter dropdown for the parse-review elements pane.
 *
 * Lets the curator narrow the visible elements to just the LLM
 * disagreements / low-confidence verdicts (~10-20% of elements on
 * average) instead of reading 100% of the page.
 *
 * Pure UI control — filtering itself happens in the parent component
 * because the predicate also depends on whether an LLM pass has run
 * at all (no verdict yet → show everything regardless of filter).
 */
export function DisagreementFilter({
  value,
  onChange,
  className,
}: DisagreementFilterProps) {
  return (
    <label
      className={
        "inline-flex items-center gap-2 text-xs text-slate-600 " +
        (className ?? "")
      }
    >
      <span>LLM filter</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value as DisagreementFilterValue)}
        className="rounded border border-slate-300 bg-white px-2 py-1 text-xs"
      >
        {OPTIONS.map((opt) => (
          <option key={opt.value} value={opt.value}>
            {opt.label}
          </option>
        ))}
      </select>
    </label>
  );
}

/**
 * Predicate used by the parent to decide whether to render an element
 * given the current filter state. Elements without an LLM verdict
 * (``llm_role == null``) are always shown — the filter only narrows
 * among elements that DO have a verdict.
 *
 * Sprint 4.5 pivot — semantics shifted:
 *   * ``auto_applied``  → chunker WILL use LLM verdict (conf ≥ 0.85).
 *   * ``needs_review``  → LLM didn't reach threshold; curator decides.
 *   * ``overridden``    → curator manually flipped this element.
 */
export function passesDisagreementFilter(
  filter: DisagreementFilterValue,
  el: {
    llm_role?: string | null;
    llm_auto_applied?: boolean;
    llm_needs_review?: boolean;
    reviewer_override?: boolean;
  },
): boolean {
  if (filter === "all") return true;
  if (el.llm_role == null) return true; // no verdict → never hide
  switch (filter) {
    case "auto_applied":
      return Boolean(el.llm_auto_applied) && !el.reviewer_override;
    case "needs_review":
      // Low confidence OR LLM verdict not yet auto-applied for any reason.
      return !el.llm_auto_applied && !el.reviewer_override;
    case "overridden":
      return Boolean(el.reviewer_override);
  }
}
