/**
 * Phase 2 agent API — streaming + health.
 *
 * Vite proxy: `/api/agent` → `agent-api:8002`. See vite.config.ts.
 *
 * Streaming uses fetch + ReadableStream rather than EventSource because
 * EventSource is GET-only and our query body is a JSON POST.
 */

import { useQuery } from "@tanstack/react-query";

export type OutputLang = "uk" | "en";
export type RefusalReason = "no_data" | "no_species" | "clarify" | "grounded";
// Phase 3 Sprint 3 — retrieval-mode override (developer toggle, not for operators).
export type RetrievalMode = "vector" | "graph" | "hybrid";

export interface AgentMetaEvent {
  query_language: string;
  output_language: OutputLang;
  species_hint: string | null;
  drug_terms: string[];
  needs_clarification: boolean;
  // Sprint 6: server-resolved session UUID. Persist in localStorage so
  // a page refresh keeps the conversation alive. Sent back as
  // `session_id` on every subsequent stream request.
  session_id: string | null;
  history_turns: number;
  // Sprint 7 Fix B: intent classification surfaced in meta.
  intent?: string;
  // Phase 3 Sprint 3: which retrieval path the request used.
  retrieval_mode?: RetrievalMode | null;
  retrieval_strategy?: "vector" | "graph";
}

export interface RetrievedChunkPreview {
  chunk_id: string;
  content_type: string | null;
  page_start: number | null;
  page_end: number | null;
  heading_path: string | null;
  document_title: string | null;
  document_id: string | null;
  distance: number | null;
  pulled_as_master: boolean;
  triggered_by_child: string | null;
  text_preview: string;
  // Phase 3 attribution (Sprint 5 defence-demo).
  source?: "vector" | "graph" | "both" | null;
  hybrid_score?: number | null;
  hybrid_score_v?: number | null;
  hybrid_score_g?: number | null;
  graph_anchor_hits?: number | null;
  graph_rel_types?: string[] | null;
  // Phase 4 lifecycle hooks (FR-8).
  published_year?: number | null;
  edition?: string | null;
  authority_level?: string | null;
  structured_content_role?: string | null;
}

export interface GraphMeta {
  matched_drugs?: string[];
  matched_conditions?: string[];
  matched_species?: string[];
  cypher?: string | null;
  rows_returned?: number;
  chunks_resolved?: number;
  chunks_dropped_missing_in_chroma?: number;
}

export interface HybridMeta {
  n_vector: number;
  n_graph: number;
  n_intersection: number;
  n_returned: number;
  weights?: { vector: number; graph: number; both_source_boost: number };
  top_chunk_sources?: Array<{ chunk_id: string; source: string; score: number }>;
}

export interface RetrievedEvent {
  count: number;
  master_pulls: number;
  chunks: RetrievedChunkPreview[];
  graph_meta?: GraphMeta | null;
  hybrid_meta?: HybridMeta | null;
}

export interface TokenEvent {
  text: string;
}

export interface CitationPayload {
  raw: string;
  document_title: string;
  heading_path: string | null;
  page_start: number;
  page_end: number;
  matched_chunk_id: string | null;
  resolved_to_master: boolean;
}

export interface CitationsEvent {
  citations: CitationPayload[];
  grounding: {
    citation_count: number;
    grounded_count: number;
    ungrounded_count: number;
    child_to_master_resolutions: number;
    all_grounded: boolean;
  };
}

export interface RefusalEvent {
  reason: RefusalReason;
  message: string;
}

export interface DoneEvent {
  refused: boolean;
  refusal_reason: RefusalReason | null;
  latency_ms: number;
  llm_meta: {
    model_id: string;
    input_tokens: number;
    output_tokens: number;
    cost_usd: number;
    latency_seconds: number;
    stop_reason: string;
    is_truncated: boolean;
  } | null;
}

export type AgentEvent =
  | { event: "meta"; data: AgentMetaEvent }
  | { event: "retrieved"; data: RetrievedEvent }
  | { event: "token"; data: TokenEvent }
  | { event: "citations"; data: CitationsEvent }
  | { event: "refusal"; data: RefusalEvent }
  | { event: "done"; data: DoneEvent };

export interface QueryStreamArgs {
  query: string;
  sessionId?: string;
  outputLanguage?: OutputLang;
  // Phase 3 Sprint 3 — pick retrieval strategy. None → auto-route by intent.
  retrievalMode?: RetrievalMode;
  signal?: AbortSignal;
}

/**
 * Async generator over the SSE stream from POST /api/agent/query/stream.
 *
 * Consume with `for await (const ev of streamAgentQuery(...))`. Each
 * yielded value is a discriminated-union event matching the backend's
 * SSE event names (meta / retrieved / token / refusal / citations / done).
 *
 * Cancellation: pass an AbortSignal; the fetch aborts and the iterator
 * cleanly exits.
 */
export async function* streamAgentQuery(
  args: QueryStreamArgs,
): AsyncGenerator<AgentEvent, void, unknown> {
  const res = await fetch("/api/agent/query/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({
      query: args.query,
      session_id: args.sessionId,
      output_language: args.outputLanguage,
      retrieval_mode: args.retrievalMode,
    }),
    signal: args.signal,
  });

  if (!res.ok || !res.body) {
    throw new Error(`Agent stream failed: HTTP ${res.status}`);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      // SSE messages are separated by blank lines (\n\n).
      let sepIdx: number;
      while ((sepIdx = buffer.indexOf("\n\n")) !== -1) {
        const rawMsg = buffer.slice(0, sepIdx);
        buffer = buffer.slice(sepIdx + 2);
        const parsed = parseSSEBlock(rawMsg);
        if (parsed) yield parsed;
      }
    }
  } finally {
    reader.releaseLock();
  }
}

function parseSSEBlock(block: string): AgentEvent | null {
  let event: string | null = null;
  let dataLines: string[] = [];
  for (const line of block.split("\n")) {
    if (line.startsWith("event: ")) event = line.slice(7).trim();
    else if (line.startsWith("data: ")) dataLines.push(line.slice(6));
  }
  if (!event || dataLines.length === 0) return null;
  try {
    const data = JSON.parse(dataLines.join("\n"));
    return { event, data } as AgentEvent;
  } catch {
    return null;
  }
}

// ── Health hook ─────────────────────────────────────────────────────────────

export interface AgentHealth {
  status: "ok" | "degraded";
  service: string;
  sprint?: string;
  db?: string;
  chroma?: string;
  bedrock_iam?: string;
  llm_model?: string;
}

export const agentKeys = {
  health: ["agent", "health"] as const,
  logs: (filter: LogsFilter) => ["agent", "logs", filter] as const,
  logDetail: (id: string) => ["agent", "logs", id] as const,
};

export function useAgentHealth(opts?: { pollMs?: number }) {
  return useQuery<AgentHealth>({
    queryKey: agentKeys.health,
    queryFn: async () => {
      const res = await fetch("/api/agent/health");
      return (await res.json()) as AgentHealth;
    },
    refetchInterval: opts?.pollMs ?? false,
    staleTime: 30_000,
  });
}

// ── Logs hooks (Sprint 5) ───────────────────────────────────────────────────

export interface LogsFilter {
  refused?: "true" | "false" | "all";
  output_lang?: "uk" | "en" | "all";
  q?: string;
  limit?: number;
  offset?: number;
}

export interface LogsListItem {
  id: string;
  session_id: string;
  created_at: string;
  query_text: string;
  query_lang: string;
  output_lang: OutputLang;
  refused: boolean;
  refusal_reason: RefusalReason | null;
  species_hint: string | null;
  retrieved_count: number;
  citation_count: number;
  latency_ms: number;
  llm_input_tokens: number | null;
  llm_output_tokens: number | null;
  llm_cost_usd: number | null;
}

export interface LogsList {
  items: LogsListItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface LogsDetail extends LogsListItem {
  filter_hints: Record<string, unknown> | null;
  retrieved: Array<Record<string, unknown>>;
  response_text: string | null;
  citations: Array<Record<string, unknown>> | null;
}

function buildLogsQuery(filter: LogsFilter): string {
  const params = new URLSearchParams();
  if (filter.refused && filter.refused !== "all") {
    params.set("refused", filter.refused);
  }
  if (filter.output_lang && filter.output_lang !== "all") {
    params.set("output_lang", filter.output_lang);
  }
  if (filter.q) params.set("q", filter.q);
  params.set("limit", String(filter.limit ?? 50));
  params.set("offset", String(filter.offset ?? 0));
  return params.toString();
}

export function useChatLogs(filter: LogsFilter) {
  return useQuery<LogsList>({
    queryKey: agentKeys.logs(filter),
    queryFn: async () => {
      const qs = buildLogsQuery(filter);
      const res = await fetch(`/api/agent/logs?${qs}`);
      if (!res.ok) throw new Error(`Logs fetch failed: HTTP ${res.status}`);
      return (await res.json()) as LogsList;
    },
    staleTime: 5_000,
  });
}

export function useChatLogDetail(id: string | null) {
  return useQuery<LogsDetail>({
    queryKey: agentKeys.logDetail(id ?? ""),
    enabled: !!id,
    queryFn: async () => {
      const res = await fetch(`/api/agent/logs/${id}`);
      if (!res.ok) throw new Error(`Log detail fetch failed: HTTP ${res.status}`);
      return (await res.json()) as LogsDetail;
    },
    staleTime: 60_000,
  });
}

/**
 * Fetch the full conversation for a session — every turn in chronological
 * order, with response_text + citations + retrieved. Used to reopen a logged
 * chat in the chat window and to restore the in-progress chat after refresh.
 */
export async function fetchSessionConversation(
  sessionId: string,
): Promise<LogsDetail[]> {
  const res = await fetch(`/api/agent/logs/session/${sessionId}`);
  if (!res.ok) {
    throw new Error(`Session conversation fetch failed: HTTP ${res.status}`);
  }
  return (await res.json()) as LogsDetail[];
}
