import { useEffect, useRef, useState } from "react";
import { Send, ShieldAlert, Sparkles } from "lucide-react";
import { useStore, sendChat } from "@/services/mockData";
import { SectionHeader } from "./ZoneGrid";

const PLACEHOLDERS = [
  "Reduce energy 15% this weekend",
  "Why did you adjust Zone 4?",
  "Cut energy 40% right now, ignore comfort",
  "Explain the last blocked decision",
  "Pre-cool for tomorrow's 9am meeting in Zone 3",
];

export function CommandBar() {
  const chat = useStore((s) => s.chat);
  const [input, setInput] = useState("");
  const [phIdx, setPhIdx] = useState(0);
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const id = setInterval(() => setPhIdx((i) => (i + 1) % PLACEHOLDERS.length), 3200);
    return () => clearInterval(id);
  }, []);
  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [chat]);

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const t = input.trim();
    if (!t) return;
    sendChat(t);
    setInput("");
  };

  return (
    <section className="panel flex flex-col p-5">
      <SectionHeader title="Command AEGIS" hint="Natural language operator interface" />
      <div ref={scrollRef} className="mt-3 flex-1 space-y-2 overflow-y-auto pr-1" style={{ maxHeight: 260, minHeight: 160 }}>
        {chat.length === 0 && (
          <div className="rounded border border-dashed border-border bg-background/40 p-3 text-xs text-muted-foreground">
            <div className="flex items-center gap-1.5 text-primary mb-1"><Sparkles className="h-3.5 w-3.5" /> AEGIS</div>
            Ready. Ask a question or issue a directive — unsafe commands will be refused with an explanation.
          </div>
        )}
        {chat.map((m) =>
          m.role === "user" ? (
            <div key={m.id} className="ml-auto max-w-[80%] rounded-lg bg-primary/15 border border-primary/30 px-3 py-2 text-sm">
              {m.text}
            </div>
          ) : m.refusal ? (
            <div key={m.id} className="max-w-[90%] rounded-lg border-l-4 border border-danger/50 border-l-danger bg-danger/5 px-3 py-2 text-sm">
              <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-widest text-danger mb-1">
                <ShieldAlert className="h-3.5 w-3.5" /> Safety Refusal
              </div>
              {m.text}
            </div>
          ) : (
            <div key={m.id} className="max-w-[90%] rounded-lg border border-border bg-background/60 px-3 py-2 text-sm">
              <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-widest text-primary mb-1">
                <Sparkles className="h-3.5 w-3.5" /> AEGIS
              </div>
              {m.text}
            </div>
          ),
        )}
      </div>
      <form onSubmit={submit} className="mt-3 flex items-center gap-2 rounded-lg border border-border bg-background/60 pr-2 focus-within:border-primary/60">
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder={`Ask AEGIS or give it a command… e.g. "${PLACEHOLDERS[phIdx]}"`}
          className="flex-1 bg-transparent px-3 py-2.5 text-sm outline-none placeholder:text-muted-foreground"
        />
        <button
          type="submit"
          className="flex h-8 w-8 items-center justify-center rounded bg-primary text-primary-foreground transition hover:opacity-90 disabled:opacity-40"
          disabled={!input.trim()}
        >
          <Send className="h-4 w-4" />
        </button>
      </form>
    </section>
  );
}
