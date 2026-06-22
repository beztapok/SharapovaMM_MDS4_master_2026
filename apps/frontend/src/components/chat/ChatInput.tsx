import { Send, StopCircle } from "lucide-react";
import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";

interface Props {
  busy: boolean;
  onSend: (query: string) => void;
  onCancel: () => void;
}

/**
 * Auto-growing textarea + send button. `Enter` submits; `Shift+Enter`
 * inserts a newline. When the agent is busy, the send button becomes a
 * stop button that aborts the in-flight stream.
 */
export function ChatInput({ busy, onSend, onCancel }: Props) {
  const [text, setText] = useState("");
  const taRef = useRef<HTMLTextAreaElement>(null);

  const submit = () => {
    const trimmed = text.trim();
    if (!trimmed || busy) return;
    onSend(trimmed);
    setText("");
    // Keep focus so the operator can immediately type a follow-up.
    requestAnimationFrame(() => taRef.current?.focus());
  };

  const onKey = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submit();
    }
  };

  return (
    <div className="border-t border-slate-200 bg-white p-3">
      <div className="flex items-end gap-2">
        <textarea
          ref={taRef}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKey}
          placeholder="Ask a question…  (Enter to send, Shift+Enter for newline)"
          rows={2}
          className="flex-1 resize-none rounded-md border border-slate-300 px-3 py-2 text-sm focus:border-emerald-500 focus:outline-none focus:ring-1 focus:ring-emerald-500"
          disabled={busy && false}  // text input stays usable so user can prep next question
          data-testid="chat-input"
        />
        {busy ? (
          <Button
            variant="outline"
            onClick={onCancel}
            className="h-10"
            data-testid="chat-cancel"
            title="Stop the running response"
          >
            <StopCircle className="mr-1 h-4 w-4" /> Stop
          </Button>
        ) : (
          <Button
            onClick={submit}
            disabled={!text.trim()}
            className="h-10"
            data-testid="chat-send"
          >
            <Send className="mr-1 h-4 w-4" /> Send
          </Button>
        )}
      </div>
    </div>
  );
}
