import type { ReactNode } from "react";
import { ExternalLink, Bot, User } from "lucide-react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import type {
  CitationPayload,
  GraphMeta,
  HybridMeta,
  RefusalReason,
  RetrievedChunkPreview,
} from "@/api/agent";
import { RefusalBanner } from "./RefusalBanner";
import { SourcesPanel } from "./SourcesPanel";

export type AssistantState = "streaming" | "complete" | "refused";

export interface AssistantMessage {
  id: string;
  role: "assistant";
  state: AssistantState;
  text: string;
  refusalReason?: RefusalReason;
  citations: CitationPayload[];
  chunks: RetrievedChunkPreview[];
  grounding?: {
    citation_count: number;
    grounded_count: number;
    ungrounded_count: number;
    all_grounded: boolean;
  };
  llmMeta?: {
    input_tokens: number;
    output_tokens: number;
    cost_usd: number;
    latency_seconds: number;
  };
  latencyMs?: number;
  // Sprint 5 defence-demo metadata captured from SSE events for the
  // trace view. None of these change the bubble's rendering; they're
  // packed into localStorage when the user opens "Details".
  query?: string;
  queryLanguage?: string;
  outputLanguage?: string;
  sessionId?: string | null;
  speciesHint?: string | null;
  drugTerms?: string[];
  intent?: string | null;
  retrievalMode?: string | null;
  retrievalStrategy?: string | null;
  graphMeta?: GraphMeta | null;
  hybridMeta?: HybridMeta | null;
}

export interface UserMessage {
  id: string;
  role: "user";
  text: string;
}

export type ChatMessageData = AssistantMessage | UserMessage;

interface Props {
  msg: ChatMessageData;
}

// ── Readability: colored alerts, airy spacing, italic citations ────────────

/** Flatten a markdown node tree to its plain text (for keyword detection). */
function flattenText(node: ReactNode): string {
  if (node == null || node === false || node === true) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(flattenText).join("");
  if (typeof node === "object" && "props" in node) {
    return flattenText((node as { props?: { children?: ReactNode } }).props?.children);
  }
  return "";
}

// Attention tiers — red for life-threatening, orange for important, calmer
// sky for recommendations. Matched case-insensitively on UA + EN markers.
const ALERT_RED = /КРИТИЧН|ПОПЕРЕДЖЕНН|ТОКСИЧН|НЕБЕЗПЕ|ЛЕТАЛЬН|ОТРУ|CRITICAL|TOXIC|WARNING|DANGER|FATAL/i;
const ALERT_AMBER = /ВАЖЛИВО|УВАГА|ЗАСТЕРЕЖ|IMPORTANT|CAUTION/i;
const ALERT_REC = /РЕКОМЕНДАЦ|ПОРАДА|RECOMMEND|ADVIC/i;

/** Tailwind text color for an alert keyword, or null if none matched. */
function alertColor(text: string): string | null {
  if (ALERT_RED.test(text)) return "text-red-600";
  if (ALERT_AMBER.test(text)) return "text-orange-600";
  if (ALERT_REC.test(text)) return "text-sky-700";
  return null;
}

const markdownComponents: Components = {
  // Airy paragraph + list spacing so blocks don't melt into one wall of text.
  p: ({ children }) => (
    <p className="mb-3 leading-relaxed last:mb-0">{children}</p>
  ),
  ul: ({ children }) => (
    <ul className="mb-3 list-disc space-y-1.5 pl-5 last:mb-0">{children}</ul>
  ),
  ol: ({ children }) => (
    <ol className="mb-3 list-decimal space-y-1.5 pl-5 last:mb-0">{children}</ol>
  ),
  li: ({ children }) => <li className="leading-relaxed">{children}</li>,
  hr: () => <hr className="my-3 border-slate-200" />,
  // Source citations (italicized via emphasizeCitations) read as muted refs.
  em: ({ children }) => (
    <em className="text-[0.92em] italic text-slate-500">{children}</em>
  ),
  // Bold keywords get the attention color of their tier.
  strong: ({ children }) => {
    const color = alertColor(flattenText(children));
    return (
      <strong className={`font-bold ${color ?? "text-slate-900"}`}>
        {children}
      </strong>
    );
  },
  h1: ({ children }) => (
    <h2 className={`mb-2 mt-1 text-base font-bold first:mt-0 ${alertColor(flattenText(children)) ?? "text-slate-900"}`}>
      {children}
    </h2>
  ),
  h2: ({ children }) => (
    <h3 className={`mb-2 mt-4 text-sm font-bold first:mt-0 ${alertColor(flattenText(children)) ?? "text-slate-900"}`}>
      {children}
    </h3>
  ),
  h3: ({ children }) => (
    <h4 className={`mb-1.5 mt-3 text-sm font-semibold first:mt-0 ${alertColor(flattenText(children)) ?? "text-slate-800"}`}>
      {children}
    </h4>
  ),
};

/**
 * Italicize inline source citations so they read as references, not body
 * text: `[Title, Section, p.X-Y]` → `*[…]*`. The negative lookahead avoids
 * real markdown links (`[text](url)`); citations never carry a `(url)`.
 */
function emphasizeCitations(md: string): string {
  return md.replace(/\[[^\]\n]*?\bp\.?\s*\d+[^\]\n]*?\](?!\()/g, (m) => `*${m}*`);
}

/**
 * One chat bubble. User messages are right-aligned slate; assistant
 * messages are left-aligned with markdown rendering. Refused responses
 * swap the bubble body for a colored RefusalBanner.
 */
export function ChatMessage({ msg }: Props) {
  if (msg.role === "user") {
    return (
      <div className="flex items-start justify-end gap-3" data-testid="chat-msg-user">
        <div className="max-w-2xl rounded-2xl rounded-tr-sm bg-slate-900 px-4 py-2.5 text-sm text-white">
          {msg.text}
        </div>
        <div className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-full bg-slate-200 text-slate-600">
          <User className="h-4 w-4" />
        </div>
      </div>
    );
  }

  const isRefused = msg.state === "refused" && msg.refusalReason;
  return (
    <div className="flex items-start gap-3" data-testid="chat-msg-assistant" data-state={msg.state}>
      <div className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-full bg-emerald-100 text-emerald-700">
        <Bot className="h-4 w-4" />
      </div>
      <div className="flex-1 max-w-3xl">
        {isRefused ? (
          <>
            <RefusalBanner reason={msg.refusalReason!} message={msg.text} />
            {/* Phase 3 Sprint 5: Details button also surfaces refusal
                traces — curator needs to inspect which chunks were
                retrieved + why grounding failed. */}
            <DetailsButton msg={msg} />
          </>
        ) : (
          <div className="rounded-2xl rounded-tl-sm border border-slate-200 bg-white px-4 py-3">
            <div
              className="prose prose-sm max-w-none text-slate-800 [&>*:first-child]:mt-0 [&>*:last-child]:mb-0"
              data-testid="chat-msg-body"
            >
              <ReactMarkdown
                remarkPlugins={[remarkGfm]}
                components={markdownComponents}
              >
                {msg.text
                  ? emphasizeCitations(msg.text)
                  : msg.state === "streaming"
                    ? "…"
                    : ""}
              </ReactMarkdown>
            </div>
            {msg.state !== "streaming" && msg.citations.length > 0 && msg.grounding && (
              <SourcesPanel
                citations={msg.citations}
                chunks={msg.chunks}
                grounding={msg.grounding}
              />
            )}
            {msg.state !== "streaming" && (
              <DetailsButton msg={msg} />
            )}
            {msg.state !== "streaming" && msg.llmMeta && (
              <div className="mt-2 flex flex-wrap items-center gap-3 text-[10px] uppercase tracking-wide text-slate-400">
                <span>{msg.llmMeta.input_tokens}→{msg.llmMeta.output_tokens} tokens</span>
                <span>${msg.llmMeta.cost_usd.toFixed(4)}</span>
                <span>{msg.llmMeta.latency_seconds.toFixed(1)}s LLM</span>
                {typeof msg.latencyMs === "number" && (
                  <span>{(msg.latencyMs / 1000).toFixed(1)}s total</span>
                )}
                {msg.retrievalStrategy && (
                  <span data-testid="strategy-pill">
                    strategy: {msg.retrievalStrategy}
                  </span>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

// Sprint 5 defence-demo: per-message "Details" button. Serializes the
// full trace blob to localStorage and opens /chat/trace/:id in a new
// tab so the reviewer can see how each phase contributed.
function DetailsButton({ msg }: { msg: AssistantMessage }) {
  const handleClick = () => {
    const traceId =
      typeof crypto !== "undefined" && "randomUUID" in crypto
        ? crypto.randomUUID()
        : `t-${Date.now()}-${Math.floor(Math.random() * 1e6)}`;
    const blob = {
      query: msg.query || "",
      answer: msg.text,
      refused: msg.state === "refused",
      refusalReason: msg.refusalReason ?? null,
      outputLanguage: msg.outputLanguage || "uk",
      sessionId: msg.sessionId ?? null,
      queryLanguage: msg.queryLanguage || "",
      speciesHint: msg.speciesHint ?? null,
      drugTerms: msg.drugTerms ?? [],
      intent: msg.intent ?? null,
      retrievalMode: msg.retrievalMode ?? null,
      retrievalStrategy: msg.retrievalStrategy ?? null,
      chunks: msg.chunks,
      graphMeta: msg.graphMeta ?? null,
      hybridMeta: msg.hybridMeta ?? null,
      citations: msg.citations,
      grounding: msg.grounding ?? null,
      latencyMs: msg.latencyMs ?? 0,
      llmMeta: msg.llmMeta
        ? {
            model_id: "claude-haiku-4-5",
            cost_usd: msg.llmMeta.cost_usd,
            input_tokens: msg.llmMeta.input_tokens,
            output_tokens: msg.llmMeta.output_tokens,
          }
        : null,
      capturedAt: new Date().toISOString(),
    };
    try {
      window.localStorage.setItem(
        `vetdoc.chat.trace.${traceId}`,
        JSON.stringify(blob),
      );
      cleanupOldTraces();
    } catch (err) {
      console.warn("Failed to persist trace blob to localStorage", err);
      // Still try to open the tab — TracePage will show "trace not found"
      // gracefully.
    }
    window.open(`/chat/trace/${traceId}`, "_blank", "noopener,noreferrer");
  };
  return (
    <button
      type="button"
      onClick={handleClick}
      data-testid="chat-msg-details"
      className="mt-2 inline-flex items-center gap-1 rounded border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] font-medium text-slate-600 hover:border-slate-300 hover:bg-slate-100"
      title="Open a new tab with phase-by-phase breakdown (Phase 2 vector → Phase 3 graph/hybrid → Phase 4 lifecycle hooks)"
    >
      <ExternalLink className="h-3 w-3" />
      Details
    </button>
  );
}

const MAX_STORED_TRACES = 20;

function cleanupOldTraces() {
  // Sliding-window cleanup so localStorage doesn't grow unbounded —
  // keep the 20 most-recently-written traces (by key ordering, which
  // is insertion order for our prefixed keys).
  try {
    const keys: string[] = [];
    for (let i = 0; i < window.localStorage.length; i++) {
      const k = window.localStorage.key(i);
      if (k && k.startsWith("vetdoc.chat.trace.")) keys.push(k);
    }
    if (keys.length <= MAX_STORED_TRACES) return;
    const excess = keys.length - MAX_STORED_TRACES;
    keys.slice(0, excess).forEach((k) => window.localStorage.removeItem(k));
  } catch {
    // Best-effort — localStorage quota errors shouldn't crash the chat.
  }
}
