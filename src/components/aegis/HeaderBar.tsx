import { Activity } from "lucide-react";
import { useStore, useFlash, formatSimTime } from "@/services/mockData";

// costSaved is a genuine net figure now (can be negative on a day the AI
// used more energy than baseline) — format the sign explicitly so a loss
// reads as "-₹500", not Math.round(...).toLocaleString()'s "₹-500".
function formatInr(v: number): string {
  const sign = v < 0 ? "-" : "";
  return `${sign}₹${Math.round(Math.abs(v)).toLocaleString("en-IN")}`;
}

function Ticker({
  label,
  value,
  unit,
  fmt,
}: {
  label: string;
  value: number;
  unit: string;
  fmt?: (v: number) => string;
}) {
  const flash = useFlash(Math.floor(value * 10));
  return (
    <div className="flex flex-col items-end min-w-[120px]">
      <span className="text-[10px] uppercase tracking-widest text-muted-foreground">{label}</span>
      <span className={`mono text-lg font-medium transition-colors ${flash ? "tick-flash" : ""}`}>
        {fmt ? fmt(value) : value.toFixed(2)}
        <span className="text-muted-foreground ml-1 text-xs">{unit}</span>
      </span>
    </div>
  );
}

export function HeaderBar() {
  const metrics = useStore((s) => s.metrics);
  const simTimeMs = useStore((s) => s.simTimeMs);

  return (
    <header className="sticky top-0 z-30 border-b border-border bg-background/85 backdrop-blur-md">
      <div className="mx-auto flex max-w-[1600px] items-center gap-6 px-6 py-3">
        <div className="flex items-center gap-3">
          <div className="relative">
            <div className="h-9 w-9 rounded-md border border-primary/40 bg-primary/10 flex items-center justify-center">
              <Activity className="h-5 w-5 text-primary" />
            </div>
          </div>
          <div className="flex flex-col leading-tight">
            <h1 className="text-lg font-semibold tracking-[0.2em]">AEGIS</h1>
            <span className="text-[10px] uppercase tracking-widest text-muted-foreground">
              Autonomous Energy Governance & Intelligence
            </span>
          </div>
        </div>

        <div className="flex items-center gap-2 rounded-full border border-ok/40 bg-ok/10 px-3 py-1">
          <span
            className="status-dot pulse-dot text-ok"
            style={{ color: "var(--ok)", backgroundColor: "var(--ok)" }}
          />
          <span className="text-[11px] font-medium uppercase tracking-widest text-ok">
            Autonomous Mode Active
          </span>
        </div>

        <div className="ml-auto flex items-center gap-8">
          <Ticker label="kWh saved today" value={metrics.kwhSavedToday} unit="kWh" />
          <Ticker label="Cost saved" value={metrics.costSaved} unit="" fmt={formatInr} />
          <Ticker label="CO₂ avoided" value={metrics.co2Avoided} unit="kg" />
          <div className="flex flex-col items-end border-l border-border pl-6">
            <span className="text-[10px] uppercase tracking-widest text-muted-foreground">
              Simulated time
            </span>
            <span className="mono text-xs">
              {simTimeMs != null ? formatSimTime(simTimeMs) : "—"}
            </span>
          </div>
        </div>
      </div>
    </header>
  );
}
