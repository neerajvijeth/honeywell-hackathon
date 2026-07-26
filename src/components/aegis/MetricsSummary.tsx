import { useStore, useFlash } from "@/services/mockData";
import { SectionHeader } from "./ZoneGrid";
import { ResponsiveContainer, LineChart, Line } from "recharts";
import { Activity, Battery, Leaf, Cpu, UserCog, Timer } from "lucide-react";
import type { LucideIcon } from "lucide-react";

function Card({
  label,
  value,
  unit,
  spark,
  icon: Icon,
  tone = "ai",
}: {
  label: string;
  value: string;
  unit?: string;
  spark: number[];
  icon: LucideIcon;
  tone?: "ai" | "ok" | "warn" | "carbon" | "energy" | "comfort";
}) {
  const flash = useFlash(value);
  const color = `var(--${tone})`;
  return (
    <div className="relative overflow-hidden rounded-lg border border-border bg-panel p-4">
      <div className="flex items-center justify-between">
        <span className="text-[10px] uppercase tracking-widest text-muted-foreground">{label}</span>
        <Icon className="h-3.5 w-3.5" style={{ color }} />
      </div>
      <div
        className={`mono mt-2 truncate text-2xl font-light transition-colors ${flash ? "tick-flash" : ""}`}
      >
        {value}
        {unit && <span className="ml-1 text-xs text-muted-foreground">{unit}</span>}
      </div>
      <div className="mt-1 h-8 -mx-1">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={spark.map((v, i) => ({ i, v }))}>
            <Line type="monotone" dataKey="v" stroke={color} strokeWidth={1.5} dot={false} />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}

export function MetricsSummary() {
  const m = useStore((s) => s.metrics);
  return (
    <section className="panel p-5">
      <SectionHeader title="Today's Metrics" hint="Rolling since 00:00 IST" />
      <div className="mt-4 grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Card
          label="Energy Saved"
          value={m.energySavedPct.toFixed(1)}
          unit="%"
          spark={m.spark}
          icon={Battery}
          tone="ok"
        />
        <Card
          label="Comfort Score"
          value={m.comfortScorePct.toFixed(1)}
          unit="%"
          spark={m.spark.map((v) => 100 - (v - 30))}
          icon={Activity}
          tone="comfort"
        />
        <Card
          label="Carbon Reduced"
          value={m.carbonReducedKg.toFixed(1)}
          unit="kg"
          spark={m.spark.map((v) => v * 0.4)}
          icon={Leaf}
          tone="carbon"
        />
        <Card
          label="Autonomous Decisions"
          value={m.autonomousDecisions.toString()}
          spark={m.spark.map((v) => v * 1.2)}
          icon={Cpu}
          tone="ai"
        />
        <Card
          label="Human Overrides"
          value={m.humanOverrides.toString()}
          spark={m.spark.map(() => 2)}
          icon={UserCog}
          tone="warn"
        />
        <Card
          label="Avg Response"
          value={m.avgResponseMs.toFixed(0)}
          unit="ms"
          spark={m.spark.map((v) => v * 4 + 100)}
          icon={Timer}
          tone="energy"
        />
      </div>
    </section>
  );
}
