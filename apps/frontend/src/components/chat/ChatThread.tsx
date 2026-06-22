import { useEffect, useRef } from "react";
import { ChatMessage, type ChatMessageData } from "./ChatMessage";

interface Props {
  messages: ChatMessageData[];
}

/**
 * Scrollable thread of chat bubbles. Auto-scrolls to bottom on new
 * messages and during streaming so the latest token is always visible.
 */
export function ChatThread({ messages }: Props) {
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages]);

  if (messages.length === 0) {
    return (
      <div className="flex h-full items-center justify-center text-center text-slate-400">
        <div>
          <div className="mb-2 text-sm">Ask a veterinary question to start the conversation.</div>
          <div className="text-xs">
            Sample queries:{" "}
            <em>"What can I give a cat to prevent worms?"</em> or{" "}
            <em>"Where is Echinococcus distributed in Europe?"</em>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6 px-4 py-6" data-testid="chat-thread">
      {messages.map((m) => (
        <ChatMessage key={m.id} msg={m} />
      ))}
      <div ref={endRef} />
    </div>
  );
}
