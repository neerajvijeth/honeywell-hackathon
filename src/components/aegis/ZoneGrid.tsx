import { useEffect, useState } from "react";
import {
  Fan,
  Snowflake,
  Flame,
  Zap,
  AlertTriangle,
  Users,
  Droplets,
  Sparkles,
  Cog,
} from "lucide-react";
import {
  useStore,
  zoneState,
  focusZone,
  setZoneAIMode,
  getZoneSavings,
  type Zone,
  type ZoneState,
  type ZoneSavings,
} from "@/services/mockData";
import { Switch } from "@/components/ui/switch";
import { ResponsiveContainer, AreaChart, Area, XAxis, YAxis, Tooltip } from "recharts";

const stateLabel: Record<ZoneState, string> = { ok: "OPTIMAL", warn: "CAUTION", danger: "ALERT" };

function HvacIcon({ z }: { z: Zone }) {
  const cls = "h-4 w-4";
  if (z.hvac === "cooling" || z.hvac === "pre-cool")
    return <Snowflake className={cls + " text-comfort"} />;
  if (z.hvac === "heating") return <Flame className={cls + " text-energy"} />;
  if (z.hvac === "fault") return <AlertTriangle className={cls + " text-danger"} />;
  return <Fan className={cls + " text-muted-foreground"} />;
}

// AEGIS focuses on controlling and showcasing one room at a time (see
// focusZone in mockData.ts) rather than a grid of all simulated zones —
// this panel is that room's live detail view, always visible (no
// click-to-open dialog needed since there's only ever one room to show).
export function ZoneGrid() {
  const zones = useStore((s) => s.zones);
  const z = focusZone(zones);

  const [savings, setSavings] = useState<ZoneSavings | null>(null);
  const [savingsLoading, setSavingsLoading] = useState(false);
  useEffect(() => {
    if (z == null) {
      setSavings(null);
      return;
    }
    setSavingsLoading(true);
    setSavings(null);
    getZoneSavings(z.id)
      .then(setSavings)
      .catch(() => setSavings(null))
      .finally(() => setSavingsLoading(false));
    // Deliberately keyed on z.id only, not the whole zone object — z is a
    // new reference on every store update (zone sensor readings refresh
    // constantly over the live WS), and savings should only be refetched
    // when the FOCUSED room actually changes, not on every sensor tick.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [z?.id]);

  if (!z) {
    return (
      <section className="panel p-5">
        <SectionHeader title="Digital Twin · Focused Room" hint="Live room state" />
        <div className="mt-4 text-xs text-muted-foreground">Waiting for zone data…</div>
      </section>
    );
  }

  const state = zoneState(z);
  const stateColor = `var(--${state === "ok" ? "ok" : state === "warn" ? "warn" : "danger"})`;

  return (
    <section className="panel p-5">
      <SectionHeader
        title="Digital Twin · Focused Room"
        hint={`${z.type} · Live room state`}
        right={
          <div className="flex items-center gap-1.5">
            <span
              className="status-dot pulse-dot"
              style={{ color: stateColor, backgroundColor: stateColor }}
            />
            <span
              className="text-[9px] font-semibold tracking-widest"
              style={{ color: stateColor }}
            >
              {stateLabel[state]}
            </span>
          </div>
        }
      />

      <div className="mt-4 flex items-center justify-between">
        <div className="flex items-center gap-2 text-lg font-medium">
          <Zap className="h-4 w-4 text-primary" /> {z.name}
        </div>
        <div className="flex items-center gap-2 rounded border border-border bg-background/40 px-2 py-1.5">
          <span
            className={`flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-widest ${z.aiEnabled ? "text-ai" : "text-muted-foreground"}`}
          >
            {z.aiEnabled ? <Sparkles className="h-3 w-3" /> : <Cog className="h-3 w-3" />}
            {z.aiEnabled ? "AI Mode" : "Rule-Based"}
          </span>
          <Switch
            checked={z.aiEnabled}
            onCheckedChange={(v) => setZoneAIMode(z.id, v)}
            aria-label={`Toggle AI mode for ${z.name}`}
          />
        </div>
      </div>

      {z.fault && (
        <div className="mt-3 flex items-center gap-1.5 rounded border border-danger/50 bg-danger/10 px-2 py-1 text-[10px] font-semibold uppercase tracking-wider text-danger">
          <AlertTriangle className="h-3 w-3" /> Sensor Fault Detected
        </div>
      )}

      <div className="mt-4 rounded border border-border bg-background/40 p-3">
        <div className="mb-2 text-[10px] uppercase tracking-widest text-muted-foreground">
          This room's savings (AI-driven vs. rule-based decisions)
        </div>
        {savingsLoading && <div className="text-xs text-muted-foreground">Loading…</div>}
        {!savingsLoading && savings && (
          <div className="grid grid-cols-4 gap-3">
            <Stat label="Energy Saved" value={`${savings.energySavedPct.toFixed(1)}%`} />
            <Stat label="kWh Saved" value={savings.totalKwhSaved.toFixed(2)} />
            <Stat label="AI Decisions" value={savings.aiDecisions.toString()} />
            <Stat label="Rule-Based" value={savings.ruleBasedDecisions.toString()} />
          </div>
        )}
        {!savingsLoading && !savings && (
          <div className="text-xs text-muted-foreground">
            No decisions logged for this zone yet.
          </div>
        )}
      </div>

      <div className="mt-3 grid grid-cols-3 gap-3 md:grid-cols-6">
        <Stat label="Temperature" value={`${z.temp.toFixed(1)}°C`} />
        <Stat label="Humidity" value={`${z.humidity.toFixed(0)}%`} />
        <Stat label="CO₂" value={`${z.co2.toFixed(0)} ppm`} />
        <Stat label="Occupancy" value={`${z.occupancy}%`} />
        <Stat label="HVAC" value={z.hvac} icon={<HvacIcon z={z} />} />
        <Stat label="PMV" value={`${z.pmv >= 0 ? "+" : ""}${z.pmv.toFixed(2)}`} />
      </div>

      <div className="mt-4">
        <div className="mb-1 text-[10px] uppercase tracking-widest text-muted-foreground">
          Temp trend (last 24 samples)
        </div>
        <div className="h-40 rounded border border-border bg-background/40 p-2">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={z.history}>
              <defs>
                <linearGradient id="tg" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="var(--ai)" stopOpacity={0.5} />
                  <stop offset="100%" stopColor="var(--ai)" stopOpacity={0} />
                </linearGradient>
              </defs>
              <XAxis dataKey="t" hide />
              <YAxis domain={["dataMin - 0.5", "dataMax + 0.5"]} hide />
              <Tooltip
                contentStyle={{
                  background: "var(--panel-2)",
                  border: "1px solid var(--border)",
                  fontSize: 12,
                }}
                labelFormatter={() => ""}
                formatter={(v: number) => [`${v.toFixed(2)}°C`, "temp"]}
              />
              <Area
                type="monotone"
                dataKey="temp"
                stroke="var(--ai)"
                strokeWidth={1.5}
                fill="url(#tg)"
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      </div>
    </section>
  );
}

function Stat({ label, value, icon }: { label: string; value: string; icon?: React.ReactNode }) {
  return (
    <div className="rounded border border-border bg-background/40 p-2">
      <div className="text-[10px] uppercase tracking-widest text-muted-foreground">{label}</div>
      <div className="mono mt-1 flex items-center gap-1.5 truncate text-sm">
        {icon}
        {value}
      </div>
    </div>
  );
}

export function SectionHeader({
  title,
  hint,
  right,
}: {
  title: string;
  hint?: string;
  right?: React.ReactNode;
}) {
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
