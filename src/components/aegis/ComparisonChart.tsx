import { useState } from "react";
import {
  ResponsiveContainer,
  AreaChart,
  Area,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
  Legend,
  ReferenceDot,
  Line,
} from "recharts";
import { useStore } from "@/services/mockData";
import { SectionHeader } from "./ZoneGrid";
import { Toggle } from "@/components/ui/toggle";

export function ComparisonChart() {
  const data = useStore((s) => s.comparison);
  const [showComfort, setShowComfort] = useState(true);
  const [showCarbon, setShowCarbon] = useState(false);

  const totalBase = data.reduce((s, d) => s + d.baseline, 0);
  const totalAi = data.reduce((s, d) => s + d.ai, 0);
  const savings = ((totalBase - totalAi) / totalBase) * 100;

  return (
    <section className="panel p-5">
      <SectionHeader
        title="AEGIS vs Baseline"
        hint="Simulated 24h energy profile"
        right={
          <div className="flex items-center gap-2 text-[10px] uppercase tracking-widest">
            <Toggle
              pressed={showComfort}
              onPressedChange={setShowComfort}
              className="h-7 px-2 text-[10px]"
            >
              Comfort violations
            </Toggle>
            <Toggle
              pressed={showCarbon}
              onPressedChange={setShowCarbon}
              className="h-7 px-2 text-[10px]"
            >
              Grid carbon
            </Toggle>
            <div className="mono ml-3 rounded border border-ok/40 bg-ok/10 px-2 py-1 text-ok">
              −{savings.toFixed(1)}% energy
            </div>
          </div>
        }
      />
      <div className="mt-4 h-72">
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={data} margin={{ top: 6, right: 10, bottom: 0, left: -10 }}>
            <defs>
              <linearGradient id="baseG" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="var(--muted-foreground)" stopOpacity={0.35} />
                <stop offset="100%" stopColor="var(--muted-foreground)" stopOpacity={0} />
              </linearGradient>
              <linearGradient id="aiG" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="var(--ai)" stopOpacity={0.55} />
                <stop offset="100%" stopColor="var(--ai)" stopOpacity={0} />
              </linearGradient>
            </defs>
            <CartesianGrid stroke="var(--grid-line)" strokeDasharray="2 4" />
            <XAxis
              dataKey="t"
              tickFormatter={(t) => `${t}:00`}
              tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
              interval={5}
            />
            <YAxis tick={{ fontSize: 10, fill: "var(--muted-foreground)" }} unit=" kWh" />
            <Tooltip
              contentStyle={{
                background: "var(--panel-2)",
                border: "1px solid var(--border)",
                fontSize: 11,
              }}
              labelFormatter={(t) => `${t}:00`}
            />
            <Legend wrapperStyle={{ fontSize: 11 }} />
            <Area
              type="monotone"
              dataKey="baseline"
              name="Baseline (rule-based)"
              stroke="var(--muted-foreground)"
              strokeWidth={1.5}
              fill="url(#baseG)"
            />
            <Area
              type="monotone"
              dataKey="ai"
              name="AEGIS (AI-optimized)"
              stroke="var(--ai)"
              strokeWidth={2}
              fill="url(#aiG)"
            />
            {showCarbon && (
              <Line
                yAxisId={0}
                type="monotone"
                dataKey="carbon"
                name="Grid gCO₂/kWh"
                stroke="var(--carbon)"
                strokeWidth={1}
                dot={false}
                strokeDasharray="3 3"
              />
            )}
            {showComfort &&
              data
                .filter((d) => d.violation === 1)
                .map((d) => (
                  <ReferenceDot
                    key={d.t}
                    x={d.t}
                    y={d.baseline}
                    r={4}
                    fill="var(--danger)"
                    stroke="var(--danger)"
                  />
                ))}
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </section>
  );
}
