import { useEffect, useRef, useState } from "react";
import { MessageSquare, Send, ShieldAlert, Sparkles, X } from "lucide-react";
import { useStore, sendChat } from "@/services/mockData";

const PLACEHOLDERS = [
  "Reduce energy 15% this weekend",
  "Why did you adjust Zone 4?",
  "Cut energy 40% right now, ignore comfort",
  "Explain the last blocked decision",
  "Pre-cool for tomorrow's 9am meeting in Zone 3",
];

export function ChatWidget() {
  const chat = useStore((s) => s.chat);
  const [open, setOpen] = useState(false);
  const [input, setInput] = useState("");
  const [phIdx, setPhIdx] = useState(0);
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const id = setInterval(() => setPhIdx((i) => (i + 1) % PLACEHOLDERS.length), 3200);
    return () => clearInterval(id);
  }, []);
  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [chat, open]);

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const t = input.trim();
    if (!t) return;
    sendChat(t);
    setInput("");
  };

  return (
    <>
      {open && (
        <div className="fixed bottom-24 right-6 z-50 flex h-[520px] w-[380px] max-w-[calc(100vw-3rem)] flex-col rounded-xl border border-border bg-background shadow-2xl">
          <div className="flex items-center justify-between border-b border-border px-4 py-3">
            <div className="flex flex-col leading-tight">
              <span className="text-sm font-semibold tracking-wide">Command AEGIS</span>
              <span className="text-[10px] uppercase tracking-widest text-muted-foreground">
                Natural language operator interface
              </span>
            </div>
            <button
              onClick={() => setOpen(false)}
              className="flex h-7 w-7 items-center justify-center rounded text-muted-foreground transition hover:bg-muted hover:text-foreground"
              aria-label="Close chat"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <div ref={scrollRef} className="flex-1 space-y-2 overflow-y-auto px-4 py-3">
            {chat.length === 0 && (
              <div className="rounded border border-dashed border-border bg-background/40 p-3 text-xs text-muted-foreground">
                <div className="mb-1 flex items-center gap-1.5 text-primary">
                  <Sparkles className="h-3.5 w-3.5" /> AEGIS
                </div>
                Ready. Ask a question or issue a directive — unsafe commands will be refused with an
                explanation.
              </div>
            )}
            {chat.map((m) =>
              m.role === "user" ? (
                <div
                  key={m.id}
                  className="ml-auto max-w-[85%] rounded-lg border border-primary/30 bg-primary/15 px-3 py-2 text-sm"
                >
                  {m.text}
                </div>
              ) : m.refusal ? (
                <div
                  key={m.id}
                  className="max-w-[90%] rounded-lg border border-l-4 border-danger/50 border-l-danger bg-danger/5 px-3 py-2 text-sm"
                >
                  <div className="mb-1 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-widest text-danger">
                    <ShieldAlert className="h-3.5 w-3.5" /> Safety Refusal
                  </div>
                  {m.text}
                </div>
              ) : (
                <div
                  key={m.id}
                  className="max-w-[90%] rounded-lg border border-border bg-background/60 px-3 py-2 text-sm"
                >
                  <div className="mb-1 flex items-center gap-1.5 text-[10px] uppercase tracking-widest text-primary">
                    <Sparkles className="h-3.5 w-3.5" /> AEGIS
                  </div>
                  {m.text}
                </div>
              ),
            )}
          </div>

          <form
            onSubmit={submit}
            className="flex items-center gap-2 border-t border-border px-3 py-3"
          >
            <input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder={`e.g. "${PLACEHOLDERS[phIdx]}"`}
              className="flex-1 rounded-lg border border-border bg-background/60 px-3 py-2.5 text-sm outline-none placeholder:text-muted-foreground focus:border-primary/60"
            />
            <button
              type="submit"
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded bg-primary text-primary-foreground transition hover:opacity-90 disabled:opacity-40"
              disabled={!input.trim()}
            >
              <Send className="h-4 w-4" />
            </button>
          </form>
        </div>
      )}

      <button
        onClick={() => setOpen((o) => !o)}
        className="fixed bottom-6 right-6 z-50 flex h-14 w-14 items-center justify-center rounded-full bg-primary text-primary-foreground shadow-xl transition hover:opacity-90"
        aria-label={open ? "Close AEGIS command chat" : "Open AEGIS command chat"}
      >
        {open ? <X className="h-6 w-6" /> : <MessageSquare className="h-6 w-6" />}
      </button>
    </>
  );
}
