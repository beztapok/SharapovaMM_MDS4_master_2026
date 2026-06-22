import { AlertTriangle, Bell, FileText, Upload as UploadIcon, Trash2 } from "lucide-react";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { StatusPill } from "@/components/ui/status-pill";
import { ListProgressIndicator } from "@/components/documents/ListProgressIndicator";
import { usePendingConflictsCount } from "@/api/conflicts";
import {
  useDeleteDocument,
  useDocuments,
  useUploadDocument,
} from "@/api/documents";
import type { DocumentLanguage } from "@/types/document";
import { formatDate } from "@/lib/utils";

export function DocumentsListPage() {
  const { data, isLoading, error } = useDocuments({ pollMs: 3000 });

  return (
    <div className="space-y-6">
      <div className="flex items-end justify-between">
        <div>
          <h1 className="text-2xl font-semibold">Documents</h1>
          <p className="text-sm text-slate-500">
            Upload veterinary PDFs and walk them through the QA pipeline.
          </p>
        </div>
      </div>

      <UploadCard />

      <Card>
        <CardHeader>
          <CardTitle>
            All documents{" "}
            <span className="ml-2 text-sm font-normal text-slate-500">
              {data ? `(${data.total})` : ""}
            </span>
          </CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {isLoading && (
            <div className="px-6 py-12 text-center text-slate-500">Loading…</div>
          )}
          {error && (
            <div className="px-6 py-12 text-center text-red-600">
              {(error as Error).message}
            </div>
          )}
          {data && data.items.length === 0 && (
            <div className="px-6 py-12 text-center text-slate-500">
              No documents yet. Upload a PDF to get started.
            </div>
          )}
          {data && data.items.length > 0 && (
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="px-6 py-3">Title</th>
                  <th className="px-6 py-3">Language</th>
                  <th className="px-6 py-3">Status</th>
                  <th className="px-6 py-3">Conflicts</th>
                  <th className="px-6 py-3">Uploaded</th>
                  <th className="px-6 py-3" />
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {data.items.map((doc) => (
                  <tr key={doc.id} className="hover:bg-slate-50">
                    <td className="px-6 py-3">
                      <Link
                        to={`/documents/${doc.id}`}
                        className="flex items-center gap-2 font-medium text-slate-900 hover:underline"
                      >
                        <FileText className="h-4 w-4 text-slate-400" />
                        {doc.title}
                      </Link>
                      <div className="ml-6 text-xs text-slate-500">
                        {doc.filename}
                      </div>
                    </td>
                    <td className="px-6 py-3 uppercase text-slate-600">
                      {doc.language}
                    </td>
                    <td className="px-6 py-3">
                      <div className="flex flex-wrap items-center gap-2">
                        <StatusPill status={doc.status} />
                        {doc.is_stuck && (
                          <Link
                            to={`/documents/${doc.id}`}
                            className="inline-flex items-center gap-1 rounded-full bg-red-50 px-2 py-0.5 text-xs font-medium text-red-700 hover:bg-red-100"
                            title="Heartbeat older than 30 min — worker likely died. Open the document to retry or mark failed."
                            data-testid="doc-stuck-badge"
                          >
                            <AlertTriangle className="h-3 w-3" />
                            Stuck
                          </Link>
                        )}
                        {doc.status === "parsing" && !doc.is_stuck && (
                          <ListProgressIndicator progress={doc.parse_progress} />
                        )}
                      </div>
                    </td>
                    <td className="px-6 py-3">
                      <DocConflictsBadge docId={doc.id} />
                    </td>
                    <td className="px-6 py-3 text-slate-600">
                      {formatDate(doc.created_at)}
                    </td>
                    <td className="px-6 py-3 text-right">
                      <DeleteAction id={doc.id} title={doc.title} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function UploadCard() {
  const fileRef = useRef<HTMLInputElement>(null);
  const [title, setTitle] = useState("");
  const [language, setLanguage] = useState<DocumentLanguage>("mixed");
  const [file, setFile] = useState<File | null>(null);
  const upload = useUploadDocument();

  const reset = () => {
    setTitle("");
    setLanguage("mixed");
    setFile(null);
    if (fileRef.current) fileRef.current.value = "";
  };

  const onFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0] ?? null;
    setFile(f);
    // Auto-fill title from filename (sans .pdf) if user hasn't typed one yet.
    // Removes the most common reason the Upload button stays disabled after
    // picking a file.
    if (f && !title.trim()) {
      setTitle(f.name.replace(/\.pdf$/i, "").trim());
    }
  };

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!file || !title.trim()) return;
    upload.mutate(
      { file, title: title.trim(), language },
      { onSuccess: reset },
    );
  };

  // Disabled-state explanation for the user — surfaces silently-failing form.
  const disabledReason = upload.isPending
    ? null
    : !file
    ? "Choose a PDF file."
    : !title.trim()
    ? "Add a title."
    : null;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <UploadIcon className="h-4 w-4" />
          Upload PDF
        </CardTitle>
      </CardHeader>
      <CardContent>
        <form onSubmit={submit} className="grid grid-cols-1 gap-4 md:grid-cols-[1fr_140px_auto]">
          <div className="space-y-2">
            <label htmlFor="upload-title" className="block text-xs font-medium text-slate-600">
              Title <span className="text-red-500">*</span>
            </label>
            <input
              id="upload-title"
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. BSAVA Manual of Canine Medicine"
              required
              className="h-9 w-full rounded-md border border-slate-300 px-3 text-sm focus:border-slate-500 focus:outline-none"
            />
          </div>
          <div className="space-y-2">
            <label htmlFor="upload-language" className="block text-xs font-medium text-slate-600">
              Language
            </label>
            <select
              id="upload-language"
              value={language}
              onChange={(e) => setLanguage(e.target.value as DocumentLanguage)}
              className="h-9 w-full rounded-md border border-slate-300 bg-white px-3 text-sm focus:border-slate-500 focus:outline-none"
            >
              <option value="en">EN</option>
              <option value="uk">UK</option>
              <option value="mixed">Mixed</option>
            </select>
          </div>
          <div className="space-y-2 self-end">
            <label htmlFor="upload-file" className="block text-xs font-medium text-slate-600">
              PDF file <span className="text-red-500">*</span>
            </label>
            {/* Native <input type=file> renders the OS/browser-locale label
                ("Обзор…", "Файл не выбран"). Hide it and drive it from a
                custom English label so the UI stays single-language. */}
            <input
              id="upload-file"
              ref={fileRef}
              type="file"
              accept="application/pdf,.pdf"
              onChange={onFileChange}
              required
              className="sr-only"
            />
            <div className="flex items-center gap-3">
              <label
                htmlFor="upload-file"
                className="cursor-pointer inline-flex items-center rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
              >
                Choose PDF
              </label>
              <span className="truncate text-xs text-slate-500">
                {file ? file.name : "No file selected"}
              </span>
            </div>
          </div>
          <div className="md:col-span-3 flex items-center gap-2">
            <Button type="submit" disabled={!file || !title.trim() || upload.isPending}>
              {upload.isPending ? "Uploading…" : "Upload"}
            </Button>
            {disabledReason && (
              <span className="text-xs text-slate-500">{disabledReason}</span>
            )}
            {upload.isError && (
              <span className="text-sm text-red-600">
                {(upload.error as Error).message}
              </span>
            )}
            {file && (
              <span className="ml-auto text-xs text-slate-500">
                {file.name} · {(file.size / 1024 / 1024).toFixed(2)} MB
              </span>
            )}
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

function DocConflictsBadge({ docId }: { docId: string }) {
  // Per-row conflict count linking to filtered curator page. Same 60s poll
  // cadence as the AppShell badge; the queries are independent (different
  // queryKey) so each doc gets its own count.
  const { data: count = 0 } = usePendingConflictsCount({ doc_id: docId });
  if (count === 0) {
    return <span className="text-xs text-slate-400">—</span>;
  }
  return (
    <Link
      to={`/curate/conflicts?doc_id=${docId}`}
      data-testid="doc-conflicts-badge"
      data-doc-id={docId}
      className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-700 hover:bg-amber-100"
    >
      <Bell className="h-3 w-3" />
      {count}
    </Link>
  );
}

function DeleteAction({ id, title }: { id: string; title: string }) {
  const del = useDeleteDocument();
  const onClick = () => {
    if (window.confirm(`Delete "${title}"? This removes the PDF and all related data.`)) {
      del.mutate(id);
    }
  };
  return (
    <Button
      variant="ghost"
      size="icon"
      onClick={onClick}
      disabled={del.isPending}
      title="Delete"
      aria-label={`Delete ${title}`}
    >
      <Trash2 className="h-4 w-4 text-slate-400 hover:text-red-600" />
    </Button>
  );
}
