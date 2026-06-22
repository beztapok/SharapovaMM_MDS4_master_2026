/**
 * Phase 3 Sprint 5 — Defence-demo trace view.
 *
 * Renders a single chat-message's phase-by-phase breakdown so reviewers
 * can see how Phase 2 (vector), Phase 3 (graph + hybrid), and Phase 4
 * (lifecycle hooks) each contribute to the final answer.
 *
 * Data flow: ChatPage stores the trace blob in localStorage under
 * `vetdoc.chat.trace.<id>` and opens this route in a new tab. We read
 * once on mount, then delete the localStorage entry so refreshing this
 * tab doesn't accumulate stale traces.
 *
 * NOT a backend-driven view — entirely client-side off the SSE event
 * data the ChatPage already collected. Robust to backend changes;
 * follows the defence narrative literally (one section per phase).
 */
import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import type {
  CitationPayload,
  GraphMeta,
  HybridMeta,
  RetrievedChunkPreview,
} from "@/api/agent";

interface TraceBlob {
  query: string;
  answer: string;
  refused: boolean;
  refusalReason: string | null;
  outputLanguage: string;
  sessionId: string | null;
  // From meta event
  queryLanguage: string;
  speciesHint: string | null;
  drugTerms: string[];
  intent: string | null;
  retrievalMode: string | null;
  retrievalStrategy: string | null;
  // From retrieved event
  chunks: RetrievedChunkPreview[];
  graphMeta: GraphMeta | null;
  hybridMeta: HybridMeta | null;
  // From citations event
  citations: CitationPayload[];
  grounding: {
    citation_count: number;
    grounded_count: number;
    ungrounded_count: number;
    all_grounded: boolean;
  } | null;
  // From done event
  latencyMs: number;
  llmMeta: {
    model_id: string;
    cost_usd: number;
    input_tokens: number;
    output_tokens: number;
  } | null;
  capturedAt: string;
}

const TRACE_KEY_PREFIX = "vetdoc.chat.trace.";

function readTraceFromLocalStorage(id: string): TraceBlob | null {
  try {
    const raw = window.localStorage.getItem(TRACE_KEY_PREFIX + id);
    if (!raw) return null;
    return JSON.parse(raw) as TraceBlob;
  } catch {
    return null;
  }
}

export function ChatTracePage() {
  const { traceId } = useParams<{ traceId: string }>();
  const [trace, setTrace] = useState<TraceBlob | null>(null);
  const [missing, setMissing] = useState(false);

  useEffect(() => {
    if (!traceId) {
      setMissing(true);
      return;
    }
    const blob = readTraceFromLocalStorage(traceId);
    if (!blob) {
      setMissing(true);
      return;
    }
    setTrace(blob);
    // NOTE: we intentionally keep the localStorage entry so a refresh
    // shows the same trace. ChatPage cleans up via a sliding window
    // when too many traces accumulate.
  }, [traceId]);

  if (missing) {
    return (
      <div className="mx-auto max-w-4xl p-8 text-sm text-slate-600">
        <h1 className="mb-3 text-2xl font-semibold text-slate-900">Trace not found</h1>
        <p>
          This trace was not in browser storage. Traces are captured at
          the moment a chat reply finishes; if this tab was opened from
          a different browser or after a Clear-all, the data is gone.
          <br />
          <Link to="/chat" className="text-blue-600 hover:underline">
            ← back to chat
          </Link>
        </p>
      </div>
    );
  }
  if (!trace) {
    return <div className="p-8 text-sm text-slate-500">Loading trace…</div>;
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6">
      <header className="space-y-2 border-b border-slate-200 pb-4">
        <h1 className="text-2xl font-semibold text-slate-900">
          How VetDoc answered your query
        </h1>
        <p className="text-sm text-slate-500">
          Phase-by-phase breakdown of one chat turn. Captured at{" "}
          <code className="text-slate-700">{trace.capturedAt}</code>.
        </p>
      </header>

      <Section
        phase="Query"
        subtitle="Operator input + preprocess analysis"
        accent="slate"
      >
        <KV label="Query" value={trace.query} pre />
        <KV label="Query language (detected)" value={trace.queryLanguage} />
        <KV label="Output language (FR-4)" value={trace.outputLanguage} />
        <KV label="Intent (auto-detected)" value={trace.intent || "—"} />
        <KV
          label="Retrieval mode (UI choice)"
          value={trace.retrievalMode || "auto (intent-routed)"}
        />
        <KV label="Selected strategy" value={trace.retrievalStrategy || "vector"} />
        <KV label="Species hint" value={trace.speciesHint || "—"} />
        <KV label="Drug terms" value={trace.drugTerms.join(", ") || "—"} />
        <KV label="Session id" value={trace.sessionId || "—"} mono />
      </Section>

      <PhaseTwoSection chunks={trace.chunks} />
      <PhaseThreeSection
        chunks={trace.chunks}
        graphMeta={trace.graphMeta}
        hybridMeta={trace.hybridMeta}
        retrievalStrategy={trace.retrievalStrategy}
      />
      <PhaseFourSection chunks={trace.chunks} />

      <Section
        phase="Answer"
        subtitle="LLM generation + grounding check"
        accent="emerald"
      >
        <KV
          label="Refused"
          value={trace.refused ? `yes (${trace.refusalReason ?? "—"})` : "no"}
        />
        <KV label="Latency" value={`${(trace.latencyMs / 1000).toFixed(1)}s`} />
        {trace.llmMeta && (
          <>
            <KV label="LLM model" value={trace.llmMeta.model_id} mono />
            <KV
              label="Token usage"
              value={`in=${trace.llmMeta.input_tokens} out=${trace.llmMeta.output_tokens}`}
            />
            <KV
              label="Cost (this turn)"
              value={`$${trace.llmMeta.cost_usd.toFixed(4)}`}
            />
          </>
        )}
        {trace.grounding && (
          <>
            <KV
              label="Citations"
              value={`${trace.grounding.citation_count} total · ${trace.grounding.grounded_count} grounded · ${trace.grounding.ungrounded_count} ungrounded`}
            />
            <KV
              label="All grounded?"
              value={trace.grounding.all_grounded ? "yes ✓" : "no — at least one citation didn't match a chunk"}
            />
          </>
        )}
        <div className="col-span-2 mt-3 rounded border border-slate-200 bg-slate-50 p-3 text-sm">
          <div className="mb-1 font-medium text-slate-600">Final answer</div>
          <div className="whitespace-pre-wrap font-mono text-xs leading-relaxed text-slate-800">
            {trace.answer || "(refused — no answer text)"}
          </div>
        </div>
      </Section>
    </div>
  );
}

// ── Phase 2 section ─────────────────────────────────────────────────────────

function PhaseTwoSection({ chunks }: { chunks: RetrievedChunkPreview[] }) {
  const vecOnly = chunks.filter((c) => c.source === "vector" || c.source === undefined || c.source === null);
  const inBoth = chunks.filter((c) => c.source === "both");
  return (
    <Section
      phase="Phase 2 — Vector retrieval"
      subtitle="multilingual-e5-large + ChromaDB MMR (k=10, λ=0.5)"
      accent="blue"
    >
      <p className="col-span-2 mb-2 text-sm text-slate-600">
        Phase 2 retrieves chunks via semantic similarity over the
        validated corpus. {vecOnly.length + inBoth.length} chunks come
        from this path
        {inBoth.length > 0 ? ` (${inBoth.length} of them were ALSO matched by the graph — cross-confirmation)` : ""}.
      </p>
      <ChunkTable
        chunks={chunks}
        filter={(c) => c.source === "vector" || c.source === "both" || c.source == null}
        emptyText="No chunks came from the vector arm in this run."
      />
    </Section>
  );
}

// ── Phase 3 section ─────────────────────────────────────────────────────────

function PhaseThreeSection({
  chunks,
  graphMeta,
  hybridMeta,
  retrievalStrategy,
}: {
  chunks: RetrievedChunkPreview[];
  graphMeta: GraphMeta | null;
  hybridMeta: HybridMeta | null;
  retrievalStrategy: string | null;
}) {
  const graphChunks = chunks.filter((c) => c.source === "graph" || c.source === "both");
  const inactive = retrievalStrategy === "vector";
  return (
    <Section
      phase="Phase 3 — GraphRAG (graph + hybrid)"
      subtitle="Neo4j Cypher over chunk_metadata.relations + U-Retrieval ranker"
      accent="purple"
      muted={inactive}
    >
      {inactive ? (
        <p className="col-span-2 text-sm text-slate-500">
          Vector-only mode was selected — Phase 3 graph retrieval did
          not run for this turn. Select <code>graph</code> or{" "}
          <code>hybrid</code> from the chat mode dropdown to enable the
          GraphRAG path.
        </p>
      ) : (
        <>
          {graphMeta && (
            <div className="col-span-2 space-y-2 rounded border border-purple-200 bg-purple-50/40 p-3 text-sm">
              <div className="font-medium text-purple-900">Graph entities matched</div>
              <div className="grid grid-cols-3 gap-3 text-xs text-slate-700">
                <EntityList label="Drugs" items={graphMeta.matched_drugs} />
                <EntityList label="Conditions" items={graphMeta.matched_conditions} />
                <EntityList label="Species" items={graphMeta.matched_species} />
              </div>
              {graphMeta.cypher && (
                <details className="text-xs">
                  <summary className="cursor-pointer text-purple-700 hover:underline">
                    Cypher executed
                  </summary>
                  <pre className="mt-1 overflow-x-auto rounded bg-slate-900 p-2 text-[11px] leading-relaxed text-emerald-200">
                    {graphMeta.cypher}
                  </pre>
                </details>
              )}
              <div className="text-xs text-slate-600">
                Rows returned by Cypher: <b>{graphMeta.rows_returned ?? 0}</b> · Resolved in Chroma:{" "}
                <b>{graphMeta.chunks_resolved ?? 0}</b> · Dropped (missing in Chroma):{" "}
                <b>{graphMeta.chunks_dropped_missing_in_chroma ?? 0}</b>
              </div>
            </div>
          )}
          {hybridMeta && (
            <div className="col-span-2 space-y-1 rounded border border-purple-200 bg-purple-50/40 p-3 text-sm">
              <div className="font-medium text-purple-900">U-Retrieval merge stats</div>
              <div className="text-xs text-slate-700">
                Vector candidates: <b>{hybridMeta.n_vector}</b> · Graph candidates:{" "}
                <b>{hybridMeta.n_graph}</b> · Intersection (both):{" "}
                <b>{hybridMeta.n_intersection}</b> · Returned top-K:{" "}
                <b>{hybridMeta.n_returned}</b>
              </div>
              {hybridMeta.weights && (
                <div className="text-xs text-slate-600">
                  Weights — vector: {hybridMeta.weights.vector}, graph:{" "}
                  {hybridMeta.weights.graph}, both-source boost:{" "}
                  {hybridMeta.weights.both_source_boost}×
                </div>
              )}
            </div>
          )}
          <ChunkTable
            chunks={chunks}
            filter={(c) => c.source === "graph" || c.source === "both"}
            emptyText={
              graphChunks.length === 0
                ? "Graph retrieval returned 0 chunks for this query (likely no matching entities in the knowledge graph)."
                : ""
            }
          />
        </>
      )}
    </Section>
  );
}

// ── Phase 4 section ─────────────────────────────────────────────────────────

function PhaseFourSection({ chunks }: { chunks: RetrievedChunkPreview[] }) {
  const withYear = chunks.filter((c) => c.published_year != null);
  const withEdition = chunks.filter((c) => c.edition != null);
  const withAuthority = chunks.filter((c) => c.authority_level != null);
  const hasAnyHook = withYear.length + withEdition.length + withAuthority.length > 0;
  return (
    <Section
      phase="Phase 4 — Corpus lifecycle"
      subtitle="published_year / edition / authority_level — source metadata for recency boost and authority-aware ranking"
      accent="amber"
      muted={!hasAnyHook}
    >
      {!hasAnyHook ? (
        <p className="col-span-2 text-sm text-slate-500">
          None of the retrieved chunks come from a document with
          lifecycle metadata set. Set it for a document via the
          lifecycle endpoint and re-run the chat — values will appear in
          the table. An empty state here is normal for any document that
          hasn't been curated yet.
        </p>
      ) : (
        <>
          <div className="col-span-2 overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-slate-200 text-left text-slate-500">
                  <th className="py-1 pr-2">Document</th>
                  <th className="py-1 pr-2">Heading path</th>
                  <th className="py-1 pr-2">Year</th>
                  <th className="py-1 pr-2">Edition</th>
                  <th className="py-1 pr-2">Authority</th>
                </tr>
              </thead>
              <tbody>
                {chunks.map((c) => (
                  <tr key={c.chunk_id} className="border-b border-slate-100">
                    <td className="py-1 pr-2">{c.document_title || "—"}</td>
                    <td className="py-1 pr-2 truncate" style={{ maxWidth: "220px" }}>
                      {c.heading_path || "—"}
                    </td>
                    <td className="py-1 pr-2 font-mono">
                      {c.published_year != null ? c.published_year : "—"}
                    </td>
                    <td className="py-1 pr-2">{c.edition || "—"}</td>
                    <td className="py-1 pr-2">{c.authority_level || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </Section>
  );
}

// ── Reusable helpers ─────────────────────────────────────────────────────────

function Section({
  phase,
  subtitle,
  accent,
  muted = false,
  children,
}: {
  phase: string;
  subtitle: string;
  accent: "slate" | "blue" | "purple" | "amber" | "emerald";
  muted?: boolean;
  children: React.ReactNode;
}) {
  const accentBorder = {
    slate: "border-slate-300",
    blue: "border-blue-300",
    purple: "border-purple-300",
    amber: "border-amber-300",
    emerald: "border-emerald-300",
  }[accent];
  const accentText = {
    slate: "text-slate-900",
    blue: "text-blue-900",
    purple: "text-purple-900",
    amber: "text-amber-900",
    emerald: "text-emerald-900",
  }[accent];
  return (
    <section
      className={`rounded-lg border-l-4 ${accentBorder} ${muted ? "bg-slate-50/40" : "bg-white"} border border-slate-200 p-4 shadow-sm`}
    >
      <header className="mb-3">
        <h2 className={`text-lg font-semibold ${accentText}`}>{phase}</h2>
        <p className="text-xs text-slate-500">{subtitle}</p>
      </header>
      <div className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm">{children}</div>
    </section>
  );
}

function KV({
  label,
  value,
  pre = false,
  mono = false,
}: {
  label: string;
  value: string;
  pre?: boolean;
  mono?: boolean;
}) {
  return (
    <>
      <div className="text-slate-500">{label}</div>
      <div
        className={`${mono ? "font-mono text-xs" : ""} ${pre ? "whitespace-pre-wrap" : ""} text-slate-900`}
      >
        {value}
      </div>
    </>
  );
}

function EntityList({ label, items }: { label: string; items?: string[] }) {
  if (!items || items.length === 0) {
    return (
      <div>
        <div className="mb-1 font-medium text-slate-500">{label}</div>
        <div className="text-slate-400">none</div>
      </div>
    );
  }
  return (
    <div>
      <div className="mb-1 font-medium text-slate-500">
        {label} <span className="text-slate-400">({items.length})</span>
      </div>
      <ul className="list-disc pl-4 text-slate-700">
        {items.slice(0, 6).map((s) => (
          <li key={s}>{s}</li>
        ))}
        {items.length > 6 && (
          <li className="text-slate-400">+ {items.length - 6} more</li>
        )}
      </ul>
    </div>
  );
}

function ChunkTable({
  chunks,
  filter,
  emptyText,
}: {
  chunks: RetrievedChunkPreview[];
  filter: (c: RetrievedChunkPreview) => boolean;
  emptyText: string;
}) {
  const filtered = useMemo(() => chunks.filter(filter), [chunks, filter]);
  if (filtered.length === 0) {
    return (
      <p className="col-span-2 text-xs italic text-slate-400">{emptyText}</p>
    );
  }
  return (
    <div className="col-span-2 overflow-x-auto">
      <table className="w-full text-xs">
        <thead>
          <tr className="border-b border-slate-200 text-left text-slate-500">
            <th className="py-1 pr-2">#</th>
            <th className="py-1 pr-2">Document</th>
            <th className="py-1 pr-2">Page</th>
            <th className="py-1 pr-2">Source</th>
            <th className="py-1 pr-2">Score (v/g)</th>
            <th className="py-1 pr-2">Preview</th>
          </tr>
        </thead>
        <tbody>
          {filtered.map((c, idx) => (
            <tr key={c.chunk_id} className="border-b border-slate-100">
              <td className="py-1 pr-2 text-slate-400">{idx + 1}</td>
              <td className="py-1 pr-2">{c.document_title || "—"}</td>
              <td className="py-1 pr-2">
                {c.page_start != null
                  ? c.page_end != null && c.page_end !== c.page_start
                    ? `${c.page_start}-${c.page_end}`
                    : c.page_start
                  : "—"}
              </td>
              <td className="py-1 pr-2 font-mono">
                <SourceBadge source={c.source} />
              </td>
              <td className="py-1 pr-2 font-mono text-[11px]">
                {c.hybrid_score_v != null || c.hybrid_score_g != null
                  ? `${c.hybrid_score_v ?? "—"} / ${c.hybrid_score_g ?? "—"}`
                  : c.distance != null
                  ? `d=${c.distance.toFixed(3)}`
                  : "—"}
              </td>
              <td className="py-1 pr-2 text-slate-700">
                {(c.text_preview || "").slice(0, 100)}
                {(c.text_preview?.length ?? 0) > 100 ? "…" : ""}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function SourceBadge({ source }: { source: RetrievedChunkPreview["source"] | undefined }) {
  if (source == null) {
    return <span className="text-slate-400">—</span>;
  }
  const cls = {
    vector: "bg-blue-100 text-blue-800",
    graph: "bg-purple-100 text-purple-800",
    both: "bg-emerald-100 text-emerald-800",
  }[source];
  return (
    <span className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${cls}`}>
      {source}
    </span>
  );
}
