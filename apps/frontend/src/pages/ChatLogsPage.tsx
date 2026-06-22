/**
 * /chat/logs — curator view of agent_queries (Sprint 5 FR-7).
 *
 * Curator-only operations:
 *   - Filter by refused / output_lang / free-text query substring
 *   - Paginate (50/page)
 *   - Click row to see full trace (retrieved chunks, citations, LLM meta)
 *   - Cross-link from chunks/citations to /documents/{id}/parse-review
 *
 * No auth — Phase 2 stays single-user localhost per spec.md §6 Q8.
 * UI strings English per invariants.md §7.
 */

import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  useChatLogDetail,
  useChatLogs,
  type LogsFilter,
  type LogsListItem,
} from "@/api/agent";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";

const PAGE_SIZE = 50;

export function ChatLogsPage() {
  const [refused, setRefused] = useState<LogsFilter["refused"]>("all");
  const [outputLang, setOutputLang] = useState<LogsFilter["output_lang"]>("all");
  const [q, setQ] = useState("");
  const [page, setPage] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const filter = useMemo<LogsFilter>(
    () => ({
      refused,
      output_lang: outputLang,
      q: q.trim() || undefined,
      limit: PAGE_SIZE,
      offset: page * PAGE_SIZE,
    }),
    [refused, outputLang, q, page],
  );

  const { data, isLoading, error } = useChatLogs(filter);
  const total = data?.total ?? 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  function resetPage<T>(setter: (v: T) => void) {
    return (v: T) => {
      setter(v);
      setPage(0);
    };
  }

  return (
    <div className="space-y-6">
      <div className="flex items-end justify-between">
        <div>
          <h1 className="text-2xl font-semibold">Chat logs</h1>
          <p className="text-sm text-slate-500">
            Query trace for the curator. Refusals surface corpus gaps.
          </p>
        </div>
        <Link to="/chat" className="text-sm text-emerald-600 hover:underline">
          ← Back to chat
        </Link>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Filters</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-slate-600">Refused</span>
            <select
              value={refused}
              onChange={(e) =>
                resetPage(setRefused)(e.target.value as LogsFilter["refused"])
              }
              className="rounded-md border border-slate-300 px-2 py-1.5 text-sm"
              data-testid="filter-refused"
            >
              <option value="all">All</option>
              <option value="true">Refused only</option>
              <option value="false">Answered only</option>
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-slate-600">Output language</span>
            <select
              value={outputLang}
              onChange={(e) =>
                resetPage(setOutputLang)(
                  e.target.value as LogsFilter["output_lang"],
                )
              }
              className="rounded-md border border-slate-300 px-2 py-1.5 text-sm"
              data-testid="filter-output-lang"
            >
              <option value="all">All</option>
              <option value="uk">UA</option>
              <option value="en">EN</option>
            </select>
          </label>
          <label className="flex flex-1 flex-col gap-1 text-xs">
            <span className="text-slate-600">Query contains</span>
            <Input
              value={q}
              onChange={(e) => resetPage(setQ)(e.target.value)}
              placeholder="amoxicillin, deworming, …"
              data-testid="filter-query"
            />
          </label>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>
            Queries{" "}
            <span className="ml-2 text-sm font-normal text-slate-500">
              {total} total · page {page + 1} / {pageCount}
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
              No queries match the current filters.
            </div>
          )}
          {data && data.items.length > 0 && (
            <table className="w-full text-sm" data-testid="logs-table">
              <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="px-4 py-3">When</th>
                  <th className="px-4 py-3">Query</th>
                  <th className="px-4 py-3">Lang</th>
                  <th className="px-4 py-3">Species</th>
                  <th className="px-4 py-3">Status</th>
                  <th className="px-4 py-3 text-right">Chunks</th>
                  <th className="px-4 py-3 text-right">Cites</th>
                  <th className="px-4 py-3 text-right">Latency</th>
                  <th className="px-4 py-3 text-right">Cost</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {data.items.map((row) => (
                  <LogRow
                    key={row.id}
                    row={row}
                    onSelect={() => setSelectedId(row.id)}
                  />
                ))}
              </tbody>
            </table>
          )}
        </CardContent>
      </Card>

      {/* Pagination */}
      {pageCount > 1 && (
        <div className="flex items-center justify-end gap-2 text-sm">
          <Button
            variant="outline"
            size="sm"
            onClick={() => setPage((p) => Math.max(0, p - 1))}
            disabled={page === 0}
            data-testid="page-prev"
          >
            Prev
          </Button>
          <span className="text-slate-500">
            {page + 1} / {pageCount}
          </span>
          <Button
            variant="outline"
            size="sm"
            onClick={() => setPage((p) => Math.min(pageCount - 1, p + 1))}
            disabled={page >= pageCount - 1}
            data-testid="page-next"
          >
            Next
          </Button>
        </div>
      )}

      {selectedId && (
        <LogDetailDrawer id={selectedId} onClose={() => setSelectedId(null)} />
      )}
    </div>
  );
}

// ── Row ────────────────────────────────────────────────────────────────────

function LogRow({
  row,
  onSelect,
}: {
  row: LogsListItem;
  onSelect: () => void;
}) {
  return (
    <tr
      className="cursor-pointer hover:bg-slate-50"
      onClick={onSelect}
      data-testid="log-row"
      data-refused={row.refused ? "true" : "false"}
    >
      <td className="px-4 py-2 text-xs text-slate-500">
        {new Date(row.created_at).toLocaleString()}
      </td>
      <td className="max-w-[28rem] truncate px-4 py-2 font-medium text-slate-900">
        {row.query_text}
      </td>
      <td className="px-4 py-2 text-xs uppercase text-slate-600">
        {row.query_lang}→{row.output_lang}
      </td>
      <td className="px-4 py-2 text-xs text-slate-600">
        {row.species_hint ?? "—"}
      </td>
      <td className="px-4 py-2">
        {row.refused ? (
          <span
            className="rounded bg-rose-100 px-2 py-0.5 text-xs font-medium text-rose-700"
            data-testid="status-refused"
          >
            refused: {row.refusal_reason}
          </span>
        ) : (
          <span className="rounded bg-emerald-100 px-2 py-0.5 text-xs font-medium text-emerald-700">
            answered
          </span>
        )}
      </td>
      <td className="px-4 py-2 text-right tabular-nums text-slate-600">
        {row.retrieved_count}
      </td>
      <td className="px-4 py-2 text-right tabular-nums text-slate-600">
        {row.citation_count}
      </td>
      <td className="px-4 py-2 text-right tabular-nums text-slate-600">
        {row.latency_ms} ms
      </td>
      <td className="px-4 py-2 text-right tabular-nums text-slate-600">
        {row.llm_cost_usd != null ? `$${row.llm_cost_usd.toFixed(4)}` : "—"}
      </td>
    </tr>
  );
}

// ── Detail drawer ──────────────────────────────────────────────────────────

function LogDetailDrawer({
  id,
  onClose,
}: {
  id: string;
  onClose: () => void;
}) {
  const { data, isLoading } = useChatLogDetail(id);
  const navigate = useNavigate();

  return (
    <div
      className="fixed inset-0 z-20 flex justify-end bg-slate-900/40"
      onClick={onClose}
    >
      <div
        className="h-full w-full max-w-3xl overflow-y-auto bg-white p-6 shadow-xl"
        onClick={(e) => e.stopPropagation()}
        data-testid="log-detail-drawer"
      >
        <div className="mb-4 flex items-start justify-between">
          <div>
            <h2 className="text-lg font-semibold">Query trace</h2>
            {data && (
              <p className="text-xs text-slate-500">
                {new Date(data.created_at).toLocaleString()} · session{" "}
                <code className="text-[10px]">
                  {data.session_id.slice(0, 8)}
                </code>
              </p>
            )}
          </div>
          <div className="flex items-center gap-2">
            {data && (
              <Button
                size="sm"
                data-testid="open-in-chat"
                onClick={() =>
                  navigate(`/chat?session=${data.session_id}`)
                }
                title="Open this whole conversation in the chat window and continue it"
              >
                Open in chat
              </Button>
            )}
            <Button variant="outline" size="sm" onClick={onClose}>
              Close
            </Button>
          </div>
        </div>

        {isLoading && <div className="text-slate-500">Loading…</div>}
        {data && (
          <div className="space-y-4">
            <section>
              <h3 className="mb-1 text-sm font-semibold text-slate-700">Query</h3>
              <p className="rounded bg-slate-50 p-3 text-sm">{data.query_text}</p>
              <div className="mt-2 text-xs text-slate-500">
                Detected {data.query_lang} · answered in {data.output_lang}
                {data.filter_hints && (
                  <pre className="mt-1 text-[11px] text-slate-400">
                    hints: {JSON.stringify(data.filter_hints)}
                  </pre>
                )}
              </div>
            </section>

            <section>
              <h3 className="mb-1 text-sm font-semibold text-slate-700">
                Response{" "}
                {data.refused && (
                  <span className="ml-2 rounded bg-rose-100 px-2 py-0.5 text-xs text-rose-700">
                    refused: {data.refusal_reason}
                  </span>
                )}
              </h3>
              <p className="whitespace-pre-wrap rounded bg-slate-50 p-3 text-sm">
                {data.response_text || (
                  <span className="text-slate-400">no response text</span>
                )}
              </p>
            </section>

            <section>
              <h3 className="mb-1 text-sm font-semibold text-slate-700">
                Retrieved chunks ({data.retrieved.length})
              </h3>
              <ul className="space-y-1 text-xs">
                {data.retrieved.map((c, i) => {
                  const docId = c["document_id"] as string | null;
                  const page = c["page_start"] as number | null;
                  const title = c["document_title"] as string | null;
                  const heading = c["heading_path"] as string | null;
                  return (
                    <li key={i} className="rounded border border-slate-200 p-2">
                      <div className="flex items-baseline justify-between gap-2">
                        <span className="font-medium">{title ?? "(unknown)"}</span>
                        {docId && page != null && (
                          <Link
                            to={`/documents/${docId}/parse-review?page=${page}`}
                            className="text-emerald-600 hover:underline"
                          >
                            open p.{page} ↗
                          </Link>
                        )}
                      </div>
                      {heading && (
                        <div className="text-slate-500">{heading}</div>
                      )}
                      <div className="text-slate-400">
                        chunk {(c["chunk_id"] as string)?.slice(0, 8)}
                        {(c["pulled_as_master"] as boolean) && " · master pull"}
                        {(c["structured_content_role"] as string | null) &&
                          ` · ${c["structured_content_role"]}`}
                      </div>
                    </li>
                  );
                })}
              </ul>
            </section>

            {data.citations && data.citations.length > 0 && (
              <section>
                <h3 className="mb-1 text-sm font-semibold text-slate-700">
                  Citations
                </h3>
                <ul className="space-y-1 text-xs">
                  {data.citations.map((c, i) => (
                    <li key={i} className="rounded border border-slate-200 p-2">
                      <code className="text-[11px]">
                        {c["raw"] as string}
                      </code>
                      {(c["matched_chunk_id"] as string | null) === null && (
                        <span className="ml-2 rounded bg-rose-100 px-1 text-[10px] text-rose-700">
                          ungrounded
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              </section>
            )}

            <section className="grid grid-cols-2 gap-2 text-xs text-slate-600">
              <div>
                Latency:{" "}
                <span className="tabular-nums">{data.latency_ms} ms</span>
              </div>
              {data.llm_input_tokens != null && (
                <div>
                  Tokens:{" "}
                  <span className="tabular-nums">
                    {data.llm_input_tokens} in / {data.llm_output_tokens} out
                  </span>
                </div>
              )}
              {data.llm_cost_usd != null && (
                <div>
                  Cost:{" "}
                  <span className="tabular-nums">
                    ${data.llm_cost_usd.toFixed(6)}
                  </span>
                </div>
              )}
            </section>
          </div>
        )}
      </div>
    </div>
  );
}
