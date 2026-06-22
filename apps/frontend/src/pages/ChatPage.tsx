import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  fetchSessionConversation,
  streamAgentQuery,
  useAgentHealth,
  type CitationPayload,
  type LogsDetail,
  type RefusalReason,
  type RetrievalMode,
  type RetrievedChunkPreview,
} from "@/api/agent";
import { ChatInput } from "@/components/chat/ChatInput";
import { ChatThread } from "@/components/chat/ChatThread";
import type {
  AssistantMessage,
  ChatMessageData,
} from "@/components/chat/ChatMessage";

const SESSION_KEY = "vetdoc.chat.sessionId";
// Phase 3 Sprint 3 — developer-only retrieval mode toggle. Persisted in
// localStorage so refreshes preserve the developer's choice. Not exposed
// to operators in production builds (UI is plain html select for Sprint 3;
// Sprint 6 may hide behind a debug flag).
const RETRIEVAL_MODE_KEY = "vetdoc.chat.retrievalMode";
type RetrievalModeUI = "auto" | RetrievalMode;

/**
 * Phase 2 chat UI. SSE-driven streaming + sources panel + refusal banner.
 *
 * State model:
 *   - `messages` holds the full conversation (user + assistant turns).
 *   - The currently-streaming assistant message is the LAST element when
 *     `busy === true`; we mutate its `text`/`citations`/`state` in place
 *     by replacing the array element (React diff sees new ref).
 *   - `abortRef` carries the AbortController for the in-flight fetch so
 *     the Stop button can cancel mid-stream.
 */
export function ChatPage() {
  const [messages, setMessages] = useState<ChatMessageData[]>([]);
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  // Sprint 6 FR-5: keep session_id across refreshes so multi-turn
  // memory survives. Sessions auto-GC after 24h (Sprint 5 TTL job);
  // stale UUIDs are harmless — the server upserts on first POST.
  const [sessionId, setSessionId] = useState<string | null>(() =>
    typeof window !== "undefined"
      ? window.localStorage.getItem(SESSION_KEY)
      : null,
  );
  useEffect(() => {
    if (sessionId) window.localStorage.setItem(SESSION_KEY, sessionId);
  }, [sessionId]);

  // Load a logged conversation into the chat window (from Logs "Open in
  // chat", or restoring the in-progress session after a refresh). Renders
  // every prior turn with full formatting — markdown, refusal banners,
  // citations — exactly as the operator saw it, and keeps the session
  // active so the operator can continue the same thread.
  const [searchParams, setSearchParams] = useSearchParams();
  const [loadingSession, setLoadingSession] = useState(false);
  const loadedRef = useRef<string | null>(null);

  const loadConversation = useCallback(async (sid: string) => {
    setLoadingSession(true);
    loadedRef.current = sid;
    try {
      const turns = await fetchSessionConversation(sid);
      setMessages(turns.flatMap(turnToMessages));
      setSessionId(sid);
      window.localStorage.setItem(SESSION_KEY, sid);
    } catch {
      // Stale/expired session (24h TTL) or network — leave the window as-is;
      // the operator can still start typing in this (or a new) session.
      loadedRef.current = null;
    } finally {
      setLoadingSession(false);
    }
  }, []);

  useEffect(() => {
    const urlSession = searchParams.get("session");
    if (urlSession && loadedRef.current !== urlSession) {
      // Opened from Logs. Load it, then drop the query param so a refresh
      // restores from localStorage (single source of truth).
      void loadConversation(urlSession).then(() =>
        setSearchParams({}, { replace: true }),
      );
      return;
    }
    // Plain refresh: restore the persisted in-progress conversation.
    if (
      !urlSession &&
      sessionId &&
      loadedRef.current !== sessionId &&
      messages.length === 0
    ) {
      void loadConversation(sessionId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams]);

  const startNewChat = useCallback(() => {
    setMessages([]);
    setSessionId(null);
    loadedRef.current = null;
    window.localStorage.removeItem(SESSION_KEY);
    if (searchParams.get("session")) setSearchParams({}, { replace: true });
  }, [searchParams, setSearchParams]);

  // Phase 3 Sprint 3: retrieval mode dropdown. "auto" leaves the field
  // unset in the API call so the server's intent-routing decides
  // (multi_hop intent → graph; otherwise → vector).
  const [retrievalMode, setRetrievalMode] = useState<RetrievalModeUI>(() => {
    if (typeof window === "undefined") return "auto";
    const stored = window.localStorage.getItem(RETRIEVAL_MODE_KEY);
    return (stored as RetrievalModeUI) || "auto";
  });
  useEffect(() => {
    window.localStorage.setItem(RETRIEVAL_MODE_KEY, retrievalMode);
  }, [retrievalMode]);

  const health = useAgentHealth({ pollMs: 30_000 });

  const handleSend = useCallback(async (query: string) => {
    if (busy) return;

    const userMsg: ChatMessageData = {
      id: cryptoUuid(),
      role: "user",
      text: query,
    };
    const asstId = cryptoUuid();
    const asstMsg: AssistantMessage = {
      id: asstId,
      role: "assistant",
      state: "streaming",
      text: "",
      citations: [],
      chunks: [],
      // Sprint 5 defence-demo — captured from SSE events for the Details
      // trace view.
      query,
      retrievalMode: retrievalMode === "auto" ? null : retrievalMode,
    };

    setMessages((prev) => [...prev, userMsg, asstMsg]);
    setBusy(true);

    const ac = new AbortController();
    abortRef.current = ac;

    try {
      for await (const ev of streamAgentQuery({
        query,
        sessionId: sessionId ?? undefined,
        retrievalMode: retrievalMode === "auto" ? undefined : retrievalMode,
        signal: ac.signal,
      })) {
        switch (ev.event) {
          case "meta":
            // Sprint 6: capture server-resolved session id on the
            // very first turn (or after Clear → null state) so the
            // next request stays in the same conversation thread.
            if (ev.data.session_id && ev.data.session_id !== sessionId) {
              setSessionId(ev.data.session_id);
            }
            patchAssistant(asstId, setMessages, (m) => ({
              ...m,
              queryLanguage: ev.data.query_language,
              outputLanguage: ev.data.output_language,
              sessionId: ev.data.session_id,
              speciesHint: ev.data.species_hint,
              drugTerms: ev.data.drug_terms,
              intent: ev.data.intent ?? null,
              retrievalStrategy: ev.data.retrieval_strategy ?? null,
            }));
            break;
          case "retrieved":
            patchAssistant(asstId, setMessages, (m) => ({
              ...m,
              chunks: ev.data.chunks,
              graphMeta: ev.data.graph_meta ?? null,
              hybridMeta: ev.data.hybrid_meta ?? null,
            }));
            break;
          case "token":
            patchAssistant(asstId, setMessages, (m) => ({
              ...m,
              text: m.text + ev.data.text,
            }));
            break;
          case "citations":
            patchAssistant(asstId, setMessages, (m) => ({
              ...m,
              citations: ev.data.citations as CitationPayload[],
              grounding: ev.data.grounding,
            }));
            break;
          case "refusal":
            // A toxicity warning that answers the question arrives via the
            // refusal channel (to replace the streamed "no info" tokens) but
            // with reason="safety" — it is NOT a refusal. Render it as a
            // normal completed bubble (the ⚠️ markdown self-styles); do not
            // show the red "Cannot ground answer" banner.
            if ((ev.data.reason as string) === "safety") {
              patchAssistant(asstId, setMessages, (m) => ({
                ...m,
                state: "complete",
                text: ev.data.message,
              }));
            } else {
              patchAssistant(asstId, setMessages, (m) => ({
                ...m,
                state: "refused",
                text: ev.data.message,
                refusalReason: ev.data.reason as RefusalReason,
              }));
            }
            break;
          case "done":
            patchAssistant(asstId, setMessages, (m) => ({
              ...m,
              state: m.state === "refused" ? "refused" : "complete",
              llmMeta: ev.data.llm_meta ?? undefined,
              latencyMs: ev.data.latency_ms,
            }));
            break;
        }
      }
    } catch (err) {
      // Abort errors are expected when user clicks Stop — render nothing
      // extra. Real network errors get a small inline note.
      const isAbort = (err as Error)?.name === "AbortError";
      if (!isAbort) {
        patchAssistant(asstId, setMessages, (m) => ({
          ...m,
          state: "complete",
          text:
            m.text + `\n\n_Connection error: ${(err as Error).message}_`,
        }));
      } else {
        patchAssistant(asstId, setMessages, (m) => ({
          ...m,
          state: "complete",
          text: m.text + (m.text ? "\n\n_…stopped by user._" : "_Cancelled._"),
        }));
      }
    } finally {
      abortRef.current = null;
      setBusy(false);
    }
  }, [busy, sessionId, retrievalMode]);

  const handleCancel = useCallback(() => {
    abortRef.current?.abort();
  }, []);

  return (
    <div className="flex h-[calc(100vh-7rem)] flex-col rounded-lg border border-slate-200 bg-white">
      <header className="flex items-center justify-between border-b border-slate-200 px-4 py-2 text-xs text-slate-500">
        <div>
          VetDoc Assistant {" · "}
          <span data-testid="agent-health">
            {health.data?.status === "ok" ? "🟢 ready" : "🟡 starting"}
          </span>
          {health.data?.llm_model && (
            <span className="ml-2 text-slate-400">
              {health.data.llm_model.split(".").pop()}
            </span>
          )}
        </div>
        <div className="flex items-center gap-4">
          <label
            className="flex items-center gap-1 text-slate-500"
            title="Phase 3 dev toggle — vector keeps Phase 2 baseline; graph uses Neo4j Cypher; auto routes by intent"
          >
            <span className="text-slate-400">Mode:</span>
            <select
              data-testid="retrieval-mode-select"
              value={retrievalMode}
              onChange={(e) => setRetrievalMode(e.target.value as RetrievalModeUI)}
              disabled={busy}
              className="rounded border border-slate-200 bg-white px-1 py-0.5 text-xs text-slate-600 focus:border-slate-400 focus:outline-none"
            >
              <option value="auto">auto</option>
              <option value="vector">vector</option>
              <option value="graph">graph</option>
              <option value="hybrid">hybrid</option>
            </select>
          </label>
          <Link
            to="/chat/logs"
            className="text-slate-500 hover:text-slate-700"
            data-testid="open-logs"
          >
            Logs
          </Link>
          <button
            onClick={startNewChat}
            className="rounded border border-slate-200 px-2 py-0.5 text-slate-600 hover:bg-slate-50 hover:text-slate-800 disabled:opacity-40"
            data-testid="new-chat"
            disabled={busy || loadingSession}
            title="Start a fresh session — leaves the current conversation behind"
          >
            + New chat
          </button>
        </div>
      </header>
      <div className="flex-1 overflow-y-auto bg-slate-50">
        {loadingSession && messages.length === 0 ? (
          <div className="p-6 text-sm text-slate-500" data-testid="loading-session">
            Loading conversation…
          </div>
        ) : (
          <ChatThread messages={messages} />
        )}
      </div>
      <ChatInput
        busy={busy || loadingSession}
        onSend={handleSend}
        onCancel={handleCancel}
      />
    </div>
  );
}

// ── Helpers ────────────────────────────────────────────────────────────────

function patchAssistant(
  id: string,
  setter: React.Dispatch<React.SetStateAction<ChatMessageData[]>>,
  patch: (m: AssistantMessage) => AssistantMessage,
) {
  setter((prev) =>
    prev.map((m) =>
      m.id === id && m.role === "assistant" ? patch(m) : m,
    ),
  );
}

function cryptoUuid(): string {
  // Browser native — no extra dep.
  return (crypto as Crypto).randomUUID();
}

/**
 * Rebuild the chat bubbles for one logged turn (user question + assistant
 * answer) from a persisted `agent_queries` row, preserving the exact
 * formatting the operator saw: markdown body, refusal banner (when the turn
 * was refused), and the citations / retrieved-chunks for the Sources/Details
 * panels. Safety answers were logged with refused=false, so they restore as
 * a normal bubble with the ⚠️ markdown — no error banner — as intended.
 */
function turnToMessages(turn: LogsDetail): ChatMessageData[] {
  const user: ChatMessageData = {
    id: `${turn.id}-u`,
    role: "user",
    text: turn.query_text,
  };
  const hints = (turn.filter_hints ?? {}) as Record<string, unknown>;
  const assistant: AssistantMessage = {
    id: `${turn.id}-a`,
    role: "assistant",
    state: turn.refused ? "refused" : "complete",
    text: turn.response_text ?? "",
    refusalReason:
      turn.refused && turn.refusal_reason ? turn.refusal_reason : undefined,
    citations: (turn.citations ?? []) as unknown as CitationPayload[],
    chunks: (turn.retrieved ?? []).map(mapLoggedChunk),
    query: turn.query_text,
    queryLanguage: turn.query_lang,
    outputLanguage: turn.output_lang,
    sessionId: turn.session_id,
    speciesHint: (hints.species as string | undefined) ?? null,
    intent: (hints.intent as string | undefined) ?? null,
    latencyMs: turn.latency_ms,
    llmMeta:
      turn.llm_input_tokens != null || turn.llm_output_tokens != null
        ? {
            input_tokens: turn.llm_input_tokens ?? 0,
            output_tokens: turn.llm_output_tokens ?? 0,
            cost_usd: turn.llm_cost_usd ?? 0,
            latency_seconds: (turn.latency_ms ?? 0) / 1000,
          }
        : undefined,
  };
  return [user, assistant];
}

function mapLoggedChunk(r: Record<string, unknown>): RetrievedChunkPreview {
  return {
    chunk_id: String(r.chunk_id ?? ""),
    content_type: (r.content_type as string | null) ?? null,
    page_start: (r.page_start as number | null) ?? null,
    page_end: (r.page_end as number | null) ?? null,
    heading_path: (r.heading_path as string | null) ?? null,
    document_title: (r.document_title as string | null) ?? null,
    document_id: (r.document_id as string | null) ?? null,
    distance: (r.distance as number | null) ?? null,
    pulled_as_master: Boolean(r.pulled_as_master),
    triggered_by_child: (r.triggered_by_child as string | null) ?? null,
    // Persisted rows don't store the body preview — Sources still lists
    // title/page/heading; the live trace shows the snippet.
    text_preview: String(r.text_preview ?? ""),
    source: (r.source as RetrievedChunkPreview["source"]) ?? null,
    published_year: (r.published_year as number | null) ?? null,
    edition: (r.edition as string | null) ?? null,
    authority_level: (r.authority_level as string | null) ?? null,
    structured_content_role:
      (r.structured_content_role as string | null) ?? null,
  };
}
