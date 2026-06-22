/**
 * Phase 4 Sprint 0 — LifecycleForm
 *
 * Inline form on DocumentDetail page for editing the 5 corpus-lifecycle
 * fields (published_year, edition, authority_level, publisher,
 * supersedes_doc_id). Persists via PATCH /api/documents/{id}/lifecycle.
 *
 * PATCH semantics — empty string in a text input → null on the wire
 * (clears the column). Unchanged fields are not sent.
 *
 * Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-1, §UI.
 * Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 0 step 7.
 */

import { useEffect, useMemo, useState } from "react";
import axios from "axios";
import { CheckCircle2 } from "lucide-react";
import { useDocuments, useUpdateDocumentLifecycle } from "@/api/documents";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  AUTHORITY_LABELS,
  AUTHORITY_LEVELS,
  type AuthorityLevel,
  type Document,
  type DocumentLifecycleUpdate,
} from "@/types/document";

interface FormState {
  published_year: string;
  published_month: string;
  edition: string;
  authority_level: AuthorityLevel | "";
  publisher: string;
  supersedes_doc_id: string;
}

function toFormState(doc: Document): FormState {
  return {
    published_year: doc.published_year != null ? String(doc.published_year) : "",
    published_month:
      doc.published_month != null ? String(doc.published_month) : "",
    edition: doc.edition ?? "",
    authority_level: doc.authority_level ?? "",
    publisher: doc.publisher ?? "",
    supersedes_doc_id: doc.supersedes_doc_id ?? "",
  };
}

// Build the PATCH payload — only include fields whose value diverged
// from the saved doc. Empty string → null (clear). Numeric fields parse
// to int (NaN guarded → skip the field).
function buildPayload(
  current: FormState,
  baseline: FormState,
): DocumentLifecycleUpdate {
  const payload: DocumentLifecycleUpdate = {};

  if (current.published_year !== baseline.published_year) {
    if (current.published_year.trim() === "") {
      payload.published_year = null;
    } else {
      const n = Number.parseInt(current.published_year, 10);
      if (!Number.isNaN(n)) payload.published_year = n;
    }
  }
  if (current.published_month !== baseline.published_month) {
    if (current.published_month.trim() === "") {
      payload.published_month = null;
    } else {
      const n = Number.parseInt(current.published_month, 10);
      if (!Number.isNaN(n) && n >= 1 && n <= 12) payload.published_month = n;
    }
  }
  if (current.edition !== baseline.edition) {
    payload.edition = current.edition.trim() === "" ? null : current.edition;
  }
  if (current.authority_level !== baseline.authority_level) {
    payload.authority_level =
      current.authority_level === "" ? null : (current.authority_level as AuthorityLevel);
  }
  if (current.publisher !== baseline.publisher) {
    payload.publisher = current.publisher.trim() === "" ? null : current.publisher;
  }
  if (current.supersedes_doc_id !== baseline.supersedes_doc_id) {
    payload.supersedes_doc_id =
      current.supersedes_doc_id.trim() === "" ? null : current.supersedes_doc_id;
  }
  return payload;
}

// Closed list of month labels — bilingual short names for the dropdown.
// Index 0 represents "—" (unspecified); 1..12 map to January..December.
const MONTH_LABELS: { value: string; label: string }[] = [
  { value: "1", label: "January" },
  { value: "2", label: "February" },
  { value: "3", label: "March" },
  { value: "4", label: "April" },
  { value: "5", label: "May" },
  { value: "6", label: "June" },
  { value: "7", label: "July" },
  { value: "8", label: "August" },
  { value: "9", label: "September" },
  { value: "10", label: "October" },
  { value: "11", label: "November" },
  { value: "12", label: "December" },
];

function isLifecycleComplete(doc: Document): boolean {
  return doc.published_year != null && !!doc.edition && !!doc.authority_level;
}

export function LifecycleForm({ doc }: { doc: Document }) {
  const baseline = useMemo(() => toFormState(doc), [doc]);
  const [form, setForm] = useState<FormState>(baseline);
  const [serverError, setServerError] = useState<string | null>(null);

  // Reset local edits whenever the upstream document changes (poll tick).
  useEffect(() => setForm(toFormState(doc)), [doc]);

  const mutation = useUpdateDocumentLifecycle(doc.id);
  const { data: allDocs } = useDocuments();
  // Candidates for supersedes_doc_id: any document except this one.
  const supersedeCandidates = (allDocs?.items ?? []).filter((d) => d.id !== doc.id);

  const payload = buildPayload(form, baseline);
  const isDirty = Object.keys(payload).length > 0;
  const complete = isLifecycleComplete(doc);

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    setServerError(null);
    try {
      await mutation.mutateAsync(payload);
    } catch (err) {
      // FastAPI error shape: { detail: string | ValidationError[] }
      if (axios.isAxiosError(err)) {
        const detail = err.response?.data?.detail;
        if (typeof detail === "string") {
          setServerError(detail);
        } else if (Array.isArray(detail) && detail.length > 0) {
          setServerError(
            detail.map((d: { loc?: string[]; msg?: string }) =>
              `${(d.loc ?? []).slice(-1)[0]}: ${d.msg ?? "invalid"}`,
            ).join("; "),
          );
        } else {
          setServerError(err.message);
        }
      } else {
        setServerError((err as Error).message);
      }
    }
  }

  function handleReset() {
    setForm(baseline);
    setServerError(null);
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-2">
          <div>
            <CardTitle>Lifecycle metadata</CardTitle>
            <CardDescription>
              Authority, publisher, edition — used by the agent for recency &amp; conflict resolution.
            </CardDescription>
          </div>
          {complete && (
            <span className="inline-flex items-center gap-1 rounded-md bg-emerald-50 px-2 py-1 text-xs font-medium text-emerald-700">
              <CheckCircle2 className="h-3 w-3" /> Lifecycle complete
            </span>
          )}
        </div>
      </CardHeader>
      <CardContent>
        <form className="space-y-4" onSubmit={handleSave}>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <Field label="Published year">
              <Input
                type="number"
                inputMode="numeric"
                min={1900}
                max={2100}
                placeholder="2024"
                value={form.published_year}
                onChange={(e) =>
                  setForm((f) => ({ ...f, published_year: e.target.value }))
                }
              />
            </Field>
            <Field label="Published month">
              <select
                className="h-9 w-full rounded-md border border-slate-300 bg-white px-3 text-sm focus:border-slate-500 focus:outline-none focus:ring-2 focus:ring-slate-200"
                value={form.published_month}
                onChange={(e) =>
                  setForm((f) => ({ ...f, published_month: e.target.value }))
                }
                title="Used to break ties between same-year publications in the conflict auto-resolver."
              >
                <option value="">— not set —</option>
                {MONTH_LABELS.map((m) => (
                  <option key={m.value} value={m.value}>
                    {m.label}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Edition">
              <Input
                placeholder="9th ed."
                maxLength={64}
                value={form.edition}
                onChange={(e) => setForm((f) => ({ ...f, edition: e.target.value }))}
              />
            </Field>
            <Field label="Authority level">
              <select
                className="h-9 w-full rounded-md border border-slate-300 bg-white px-3 text-sm focus:border-slate-500 focus:outline-none focus:ring-2 focus:ring-slate-200"
                value={form.authority_level}
                onChange={(e) =>
                  setForm((f) => ({
                    ...f,
                    authority_level: e.target.value as AuthorityLevel | "",
                  }))
                }
              >
                <option value="">— not set —</option>
                {AUTHORITY_LEVELS.map((lvl) => (
                  <option key={lvl} value={lvl}>
                    {AUTHORITY_LABELS[lvl]}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Publisher">
              <Input
                placeholder="BSAVA, ESCCAP, WSAVA…"
                maxLength={128}
                value={form.publisher}
                onChange={(e) => setForm((f) => ({ ...f, publisher: e.target.value }))}
              />
            </Field>
            <Field label="Supersedes (older edition)" className="md:col-span-2">
              <select
                className="h-9 w-full rounded-md border border-slate-300 bg-white px-3 text-sm focus:border-slate-500 focus:outline-none focus:ring-2 focus:ring-slate-200"
                value={form.supersedes_doc_id}
                onChange={(e) =>
                  setForm((f) => ({ ...f, supersedes_doc_id: e.target.value }))
                }
              >
                <option value="">— none —</option>
                {supersedeCandidates.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.title}
                    {d.edition ? ` · ${d.edition}` : ""}
                    {d.published_year ? ` · ${d.published_year}` : ""}
                  </option>
                ))}
              </select>
            </Field>
          </div>

          {serverError && (
            <p className="text-sm text-red-600">{serverError}</p>
          )}

          <div className="flex items-center gap-2">
            <Button
              type="submit"
              disabled={!isDirty || mutation.isPending}
            >
              {mutation.isPending ? "Saving…" : "Save"}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={handleReset}
              disabled={!isDirty || mutation.isPending}
            >
              Reset
            </Button>
            {!isDirty && !mutation.isPending && !serverError && (
              <span className="text-xs text-slate-500">No unsaved changes</span>
            )}
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

function Field({
  label,
  className,
  children,
}: {
  label: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <label className={`block space-y-1 text-sm ${className ?? ""}`}>
      <span className="font-medium text-slate-700">{label}</span>
      {children}
    </label>
  );
}
