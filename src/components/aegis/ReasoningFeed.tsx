import { useEffect, useMemo, useRef } from "react";
import { useStore, formatSimTime, focusZone, type AgentSource } from "@/services/mockData";
import { SectionHeader } from "./ZoneGrid";

const sourceColor: Record<AgentSource, string> = {
  "Energy Agent": "var(--energy)",
  "Comfort Agent": "var(--comfort)",
  "Carbon Agent": "var(--carbon)",
  Supervisor: "var(--supervisor)",
  "Safety Validator": "var(--danger)",
};

export function ReasoningFeed() {
  const zones = useStore((s) => s.zones);
  const allFeed = useStore((s) => s.feed);
  const focusId = focusZone(zones)?.id;
  // Older lines pushed before live_feed.py's zoneId field existed carry no
  // zoneId at all — show those too rather than silently dropping them.
  const feed = useMemo(
    () => allFeed.filter((l) => l.zoneId == null || l.zoneId === focusId),
    [allFeed, focusId],
  );
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (ref.current) ref.current.scrollTop = 0;
  }, [feed]);

  return (
    <section className="panel flex flex-col p-5">
      <SectionHeader
        title="Live AI Reasoning"
        hint="Agents · Supervisor · Safety Validator · simulated-clock timestamps"
        right={
          <div className="flex items-center gap-3 text-[10px] uppercase tracking-widest text-muted-foreground">
            <Legend color="var(--energy)" label="Energy" />
            <Legend color="var(--comfort)" label="Comfort" />
            <Legend color="var(--carbon)" label="Carbon" />
            <Legend color="var(--danger)" label="Safety" />
          </div>
        }
      />
      <div
        ref={ref}
        className="mono mt-3 flex-1 overflow-y-auto rounded border border-border bg-background/60 p-3 text-[12px] leading-relaxed"
        style={{ maxHeight: 360 }}
      >
        {feed.length === 0 && (
          <div className="text-muted-foreground">Waiting for agent activity…</div>
        )}
        {feed.map((l) => (
          <div
            key={l.id}
            className="whitespace-pre-wrap animate-in fade-in slide-in-from-top-1 duration-300"
          >
            <span className="text-muted-foreground">[{formatSimTime(l.t)}] </span>
            <span style={{ color: sourceColor[l.source] }} className="font-medium">
              {l.source}:
            </span>{" "}
            <span className={l.rejected ? "text-danger" : "text-foreground/90"}>{l.message}</span>
          </div>
        ))}
      </div>
    </section>
  );
}

function Legend({ color, label }: { color: string; label: string }) {
  return (
    <span className="flex items-center gap-1">
      <span className="inline-block h-1.5 w-1.5 rounded-full" style={{ background: color }} />
      {label}
    </span>
  );
}
