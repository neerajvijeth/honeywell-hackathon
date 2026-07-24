import { useState } from "react";
import { Fan, Snowflake, Flame, Zap, AlertTriangle, Users, Thermometer, Droplets } from "lucide-react";
import { useStore, zoneState, type Zone, type ZoneState } from "@/services/mockData";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ResponsiveContainer, AreaChart, Area, XAxis, YAxis, Tooltip } from "recharts";

const stateStyles: Record<ZoneState, string> = {
  ok: "border-ok/40 shadow-[0_0_0_1px_var(--ok)]/10",
  warn: "border-warn/50",
  danger: "border-danger/60",
};
const stateGlow: Record<ZoneState, string> = {
  ok: "from-ok/10",
  warn: "from-warn/15",
  danger: "from-danger/20",
};
const stateLabel: Record<ZoneState, string> = { ok: "OPTIMAL", warn: "CAUTION", danger: "ALERT" };

function HvacIcon({ z }: { z: Zone }) {
  const cls = "h-3.5 w-3.5";
  if (z.hvac === "cooling" || z.hvac === "pre-cool") return <Snowflake className={cls + " text-comfort"} />;
  if (z.hvac === "heating") return <Flame className={cls + " text-energy"} />;
  if (z.hvac === "fault") return <AlertTriangle className={cls + " text-danger"} />;
  return <Fan className={cls + " text-muted-foreground"} />;
}

function ZoneCard({ z, onClick }: { z: Zone; onClick: () => void }) {
  const state = zoneState(z);
  return (
    <button
      onClick={onClick}
      className={`group relative overflow-hidden rounded-lg border bg-panel p-4 text-left transition-all hover:-translate-y-0.5 hover:shadow-lg ${stateStyles[state]}`}
    >
      <div className={`pointer-events-none absolute inset-0 bg-gradient-to-br ${stateGlow[state]} to-transparent opacity-70`} />
      <div className="relative flex items-start justify-between">
        <div>
          <div className="text-[10px] uppercase tracking-widest text-muted-foreground">{z.type}</div>
          <div className="mt-0.5 text-sm font-medium">{z.name}</div>
        </div>
        <div className="flex items-center gap-1.5">
          <span
            className="status-dot pulse-dot"
            style={{ color: `var(--${state === "ok" ? "ok" : state === "warn" ? "warn" : "danger"})`, backgroundColor: `var(--${state === "ok" ? "ok" : state === "warn" ? "warn" : "danger"})` }}
          />
          <span
            className="text-[9px] font-semibold tracking-widest"
            style={{ color: `var(--${state === "ok" ? "ok" : state === "warn" ? "warn" : "danger"})` }}
          >
            {stateLabel[state]}
          </span>
        </div>
      </div>

      <div className="relative mt-4 flex items-end justify-between">
        <div>
          <div className="mono text-3xl font-light leading-none">{z.temp.toFixed(1)}<span className="text-base text-muted-foreground">°C</span></div>
          <div className="mt-1 flex items-center gap-3 text-[11px] text-muted-foreground">
            <span className="flex items-center gap-1"><Droplets className="h-3 w-3" /> <span className="mono">{z.humidity.toFixed(0)}%</span></span>
            <span className="flex items-center gap-1"><Users className="h-3 w-3" /> <span className="mono">{z.occupancy}%</span></span>
          </div>
        </div>
        <div className="flex flex-col items-end gap-1">
          <div className="flex items-center gap-1.5 rounded border border-border bg-background/40 px-2 py-1 text-[10px] uppercase tracking-wider text-muted-foreground">
            <HvacIcon z={z} /> {z.hvac}
          </div>
          <div className="text-[10px] text-muted-foreground">
            PMV <span className="mono text-foreground">{z.pmv >= 0 ? "+" : ""}{z.pmv.toFixed(2)}</span>
          </div>
        </div>
      </div>

      {z.fault && (
        <div className="relative mt-3 flex items-center gap-1.5 rounded border border-danger/50 bg-danger/10 px-2 py-1 text-[10px] font-semibold uppercase tracking-wider text-danger">
          <AlertTriangle className="h-3 w-3" /> Sensor Fault Detected
        </div>
      )}
    </button>
  );
}

export function ZoneGrid() {
  const zones = useStore((s) => s.zones);
  const [openId, setOpenId] = useState<number | null>(null);
  const open = zones.find((z) => z.id === openId) ?? null;

  return (
    <section className="panel p-5">
      <SectionHeader title="Digital Twin · Zone Grid" hint="Live building state" />
      <div className="mt-4 grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-4">
        {zones.map((z) => (
          <ZoneCard key={z.id} z={z} onClick={() => setOpenId(z.id)} />
        ))}
      </div>

      <Dialog open={!!open} onOpenChange={(v) => !v && setOpenId(null)}>
        <DialogContent className="max-w-2xl">
          {open && (
            <>
              <DialogHeader>
                <DialogTitle className="flex items-center gap-2">
                  <Zap className="h-4 w-4 text-primary" /> {open.name}
                </DialogTitle>
              </DialogHeader>
              <div className="grid grid-cols-3 gap-3">
                <Stat label="Temperature" value={`${open.temp.toFixed(1)}°C`} />
                <Stat label="Humidity" value={`${open.humidity.toFixed(0)}%`} />
                <Stat label="CO₂" value={`${open.co2} ppm`} />
                <Stat label="Occupancy" value={`${open.occupancy}%`} />
                <Stat label="HVAC" value={open.hvac} />
                <Stat label="PMV" value={`${open.pmv >= 0 ? "+" : ""}${open.pmv.toFixed(2)}`} />
              </div>
              <div className="mt-2">
                <div className="text-[10px] uppercase tracking-widest text-muted-foreground mb-1">Temp trend (last 24 samples)</div>
                <div className="h-40 rounded border border-border bg-background/40 p-2">
                  <ResponsiveContainer width="100%" height="100%">
                    <AreaChart data={open.history}>
                      <defs>
                        <linearGradient id="tg" x1="0" y1="0" x2="0" y2="1">
                          <stop offset="0%" stopColor="var(--ai)" stopOpacity={0.5} />
                          <stop offset="100%" stopColor="var(--ai)" stopOpacity={0} />
                        </linearGradient>
                      </defs>
                      <XAxis dataKey="t" hide />
                      <YAxis domain={["dataMin - 0.5", "dataMax + 0.5"]} hide />
                      <Tooltip contentStyle={{ background: "var(--panel-2)", border: "1px solid var(--border)", fontSize: 12 }} labelFormatter={() => ""} formatter={(v: number) => [`${v.toFixed(2)}°C`, "temp"]} />
                      <Area type="monotone" dataKey="temp" stroke="var(--ai)" strokeWidth={1.5} fill="url(#tg)" />
                    </AreaChart>
                  </ResponsiveContainer>
                </div>
              </div>
            </>
          )}
        </DialogContent>
      </Dialog>
    </section>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded border border-border bg-background/40 p-2">
      <div className="text-[10px] uppercase tracking-widest text-muted-foreground">{label}</div>
      <div className="mono mt-1 text-sm">{value}</div>
    </div>
  );
}

export function SectionHeader({ title, hint, right }: { title: string; hint?: string; right?: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between border-b border-border pb-2">
      <div>
        <h2 className="text-sm font-semibold tracking-wider uppercase">{title}</h2>
        {hint && <p className="text-[11px] text-muted-foreground">{hint}</p>}
      </div>
      {right}
    </div>
  );
}
