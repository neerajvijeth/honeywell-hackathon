import { ShieldCheck } from "lucide-react";
import { useStore } from "@/services/mockData";
import { SectionHeader } from "./ZoneGrid";

function fmt(t: number) {
  return new Date(t).toLocaleTimeString("en-GB", { hour12: false });
}

export function NearMissLedger() {
  const misses = useStore((s) => s.nearMisses);
  return (
    <section className="panel p-5">
      <SectionHeader
        title="Near-Miss Ledger"
        hint="Safety Validator interventions"
        right={
          <div className="flex items-center gap-1 text-[10px] uppercase tracking-widest text-ok">
            <ShieldCheck className="h-3.5 w-3.5" /> Safety Layer Active
          </div>
        }
      />
      <ul className="mt-3 space-y-2 max-h-72 overflow-y-auto pr-1">
        {misses.map((m) => (
          <li key={m.id} className="rounded border border-danger/25 bg-danger/5 p-2.5 text-xs">
            <div className="flex items-center justify-between">
              <span className="text-[10px] font-semibold uppercase tracking-widest text-danger">Rejected</span>
              <span className="mono text-[10px] text-muted-foreground">{fmt(m.t)} · Zone {m.zoneId}</span>
            </div>
            <div className="mt-1 text-foreground/90">{m.proposal}</div>
            <div className="text-muted-foreground">— {m.reason}</div>
          </li>
        ))}
      </ul>
    </section>
  );
}
