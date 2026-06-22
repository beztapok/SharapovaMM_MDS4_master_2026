import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { AlertTriangle, CheckCircle2, X, XCircle } from "lucide-react";
import { cn } from "@/lib/utils";

// Phase 1 UX-polish §12.5 / FR-UX19 — global toast notification system.
//
// Zero dependencies (no react-hot-toast / sonner / etc) to keep bundle
// small and the contract explicit. Mounted once via ``ToastProvider``
// on AppShell; any component calls ``useToast().push({...})`` to
// surface a notification.

export type ToastKind = "success" | "error" | "warning" | "info";

export interface ToastAction {
  label: string;
  /** Click handler. Called BEFORE the toast is dismissed so the action
   * can navigate without race with the unmount. */
  onClick: () => void;
}

export interface ToastInput {
  /** Stable identity for dedup. If a toast with the same id already
   * exists in the stack, push is a no-op. */
  id: string;
  kind: ToastKind;
  title: string;
  description?: string;
  /** Optional primary action (e.g. "Open document"). Renders as a
   * button on the right side of the toast. */
  action?: ToastAction;
  /** Milliseconds before auto-dismiss. Set to 0 for sticky toasts. */
  durationMs?: number;
}

interface ToastInternal extends ToastInput {
  createdAt: number;
}

interface ToastContextValue {
  push: (toast: ToastInput) => void;
  dismiss: (id: string) => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

// At most this many toasts visible simultaneously. Older toasts drop
// off the top of the stack to keep the UI uncluttered.
const MAX_VISIBLE = 4;
const DEFAULT_DURATION_MS = 10_000;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastInternal[]>([]);
  // Track timers per-toast so dismiss can cancel them.
  const timersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());

  const dismiss = useCallback((id: string) => {
    const timer = timersRef.current.get(id);
    if (timer) {
      clearTimeout(timer);
      timersRef.current.delete(id);
    }
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const push = useCallback(
    (input: ToastInput) => {
      setToasts((prev) => {
        // Dedup: same id already in stack → no-op (preserves original
        // createdAt + remaining time).
        if (prev.some((t) => t.id === input.id)) {
          return prev;
        }
        const next: ToastInternal = { ...input, createdAt: Date.now() };
        // Trim from the top once the stack exceeds MAX_VISIBLE.
        const merged = [...prev, next];
        if (merged.length > MAX_VISIBLE) {
          const dropped = merged.slice(0, merged.length - MAX_VISIBLE);
          for (const t of dropped) {
            const timer = timersRef.current.get(t.id);
            if (timer) {
              clearTimeout(timer);
              timersRef.current.delete(t.id);
            }
          }
          return merged.slice(-MAX_VISIBLE);
        }
        return merged;
      });

      const duration = input.durationMs ?? DEFAULT_DURATION_MS;
      if (duration > 0) {
        const timer = setTimeout(() => dismiss(input.id), duration);
        timersRef.current.set(input.id, timer);
      }
    },
    [dismiss],
  );

  // Cleanup all timers on unmount (StrictMode-safe).
  useEffect(() => {
    const timers = timersRef.current;
    return () => {
      for (const timer of timers.values()) clearTimeout(timer);
      timers.clear();
    };
  }, []);

  const ctx = useMemo<ToastContextValue>(() => ({ push, dismiss }), [push, dismiss]);

  return (
    <ToastContext.Provider value={ctx}>
      {children}
      <ToastStack toasts={toasts} onDismiss={dismiss} />
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const ctx = useContext(ToastContext);
  if (!ctx) {
    throw new Error("useToast must be used inside <ToastProvider>");
  }
  return ctx;
}

function ToastStack({
  toasts,
  onDismiss,
}: {
  toasts: ToastInternal[];
  onDismiss: (id: string) => void;
}) {
  if (typeof document === "undefined") return null;
  return createPortal(
    <div
      className="fixed bottom-4 right-4 z-50 flex w-full max-w-sm flex-col gap-2 pointer-events-none"
      role="region"
      aria-label="Notifications"
    >
      {toasts.map((t) => (
        <ToastCard key={t.id} toast={t} onDismiss={() => onDismiss(t.id)} />
      ))}
    </div>,
    document.body,
  );
}

function ToastCard({
  toast,
  onDismiss,
}: {
  toast: ToastInternal;
  onDismiss: () => void;
}) {
  const Icon =
    toast.kind === "success"
      ? CheckCircle2
      : toast.kind === "error"
        ? XCircle
        : toast.kind === "warning"
          ? AlertTriangle
          : CheckCircle2;
  const accent =
    toast.kind === "success"
      ? "border-l-4 border-l-emerald-500"
      : toast.kind === "error"
        ? "border-l-4 border-l-red-500"
        : toast.kind === "warning"
          ? "border-l-4 border-l-amber-500"
          : "border-l-4 border-l-slate-400";
  const iconColor =
    toast.kind === "success"
      ? "text-emerald-600"
      : toast.kind === "error"
        ? "text-red-600"
        : toast.kind === "warning"
          ? "text-amber-600"
          : "text-slate-600";

  return (
    <div
      role="status"
      data-testid="toast"
      data-toast-id={toast.id}
      data-toast-kind={toast.kind}
      className={cn(
        "pointer-events-auto flex items-start gap-3 rounded-md bg-white shadow-lg ring-1 ring-slate-200 p-3",
        accent,
      )}
    >
      <Icon className={cn("mt-0.5 h-5 w-5 shrink-0", iconColor)} />
      <div className="min-w-0 flex-1">
        <div className="text-sm font-medium text-slate-900">{toast.title}</div>
        {toast.description && (
          <div className="mt-0.5 break-words text-xs text-slate-600">
            {toast.description}
          </div>
        )}
        {toast.action && (
          <button
            type="button"
            onClick={() => {
              toast.action!.onClick();
              onDismiss();
            }}
            className="mt-2 text-xs font-medium text-slate-700 underline hover:text-slate-900"
          >
            {toast.action.label}
          </button>
        )}
      </div>
      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss notification"
        className="ml-1 rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
      >
        <X className="h-4 w-4" />
      </button>
    </div>
  );
}
